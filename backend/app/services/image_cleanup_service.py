"""A-28: limpieza DURABLE de imagenes de registros eliminados.

Orden obligatorio al borrar un registro (la imagen NUNCA se toca antes de confirmar el DELETE en BigQuery):

    resolver las imagenes en el servidor (desde el registro real)
    -> registrar la INTENCION de limpieza (AWAITING_DELETE) en BigQuery         (no toca el FTPS)
    -> DELETE del registro en BigQuery
    -> confirmar la limpieza (PENDING)
    -> mover cada imagen a la papelera (FTPS)  -> COMPLETED / MISSING / SKIPPED_SHARED / FAILED

El estado vive en `catalog_manager.imagenes_pendientes` (no en memoria, ni en logs, ni en la auditoria fail-open), asi que
sobrevive a reinicios y a varias instancias de Cloud Run. Un reintento es seguro e idempotente. Si el proceso muere entre el
DELETE y la confirmacion, la fila queda en AWAITING_DELETE y `process_pending` la reconcilia: si el registro ya no existe
pasa a PENDING; si todavia existe, se CANCELA (la imagen sigue siendo de un registro vivo y no se mueve).

No hay purga ni borrado definitivo: solo mover de activo a papelera (recuperable).
"""

import logging
import uuid

from fastapi import HTTPException
from google.api_core.exceptions import NotFound
from google.cloud import bigquery

from app.config import settings
from app.services import ftp_trash, image_operations
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_DATA_READ, build_job_config
from app.services.catalog_folders import images_folder
from app.services.catalog_service import catalog_service
from app.services.ftp_service import OrgFolder, UnsafeFtpValue, ftp_service, organization_root
from app.utils.ops_events import emit_error

logger = logging.getLogger(__name__)

TABLE = "imagenes_pendientes"
AWAITING_DELETE = "AWAITING_DELETE"      # intencion registrada ANTES del DELETE: el registro aun puede existir
PENDING = "PENDING"                      # el registro ya no existe: falta mover la imagen
COMPLETED = "COMPLETED"                  # la imagen esta en la papelera
MISSING = "MISSING"                      # la imagen ya no estaba: estado final explicito
SKIPPED_SHARED = "SKIPPED_SHARED"        # otro registro vivo referencia ese archivo: no se mueve
FAILED = "FAILED"                        # fallo del FTPS: se reintenta
CANCELLED = "CANCELLED"                  # el DELETE no ocurrio: el registro sigue vivo
RETRYABLE = (PENDING, FAILED)
FINAL = (COMPLETED, MISSING, SKIPPED_SHARED, CANCELLED)
AWAITING_STALE_MINUTES = 10


def _table() -> str:
    return f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{TABLE}"


def _query(sql: str, params: list):
    return bigquery_service.client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))


def _p(name: str, value, kind: str = "STRING"):
    return bigquery.ScalarQueryParameter(name, kind, value)


class ImageCleanupService:

    # --- 1) Resolver y registrar la intencion (antes del DELETE) -------------------------------------

    def collect(self, catalog: dict, organization: dict, registro_id: str):
        """Imagenes del registro REAL (catalog_id + registro_id), con carpeta resuelta en el servidor.
        Devuelve (refs, rejected): `rejected` son campos cuyo nombre o carpeta no son seguros (A-01/A-07)."""

        image_files = catalog_service.get_record_image_files(catalog_id=catalog["catalogo_id"], registro_id=registro_id)

        if not image_files:
            return [], []

        if not (catalog.get("ruta_imagenes") or organization.get("ruta_ftp_base")):
            return [], [image["field_name"] for image in image_files]

        try:
            folder = images_folder(organization, catalog)
        except UnsafeFtpValue:
            return [], [image["field_name"] for image in image_files]

        refs, rejected, seen = [], [], set()

        for image in image_files:
            try:
                filename = ftp_service.safe_filename(image["filename"])
            except UnsafeFtpValue:
                rejected.append(image["field_name"])
                continue

            if filename in seen:                       # el mismo archivo en dos campos del mismo registro: una sola limpieza
                continue

            seen.add(filename)
            cleanup_id = str(uuid.uuid4())
            refs.append({
                "cleanup_id": cleanup_id, "registro_id": registro_id, "organizacion_id": catalog["organizacion_id"],
                "catalogo_id": catalog["catalogo_id"], "campo": image["field_name"], "archivo": filename,
                "carpeta": folder.path, "raiz": folder.root, "destino": ftp_trash.trash_name(cleanup_id, filename),
            })

        return refs, rejected

    def register_intent(self, refs: list[dict]) -> None:
        for ref in refs:
            _query(
                f"""
                INSERT INTO `{_table()}`
                  (cleanup_id, registro_id, organizacion_id, catalogo_id, campo, archivo, carpeta, raiz, destino, estado, intentos, creado, actualizado)
                VALUES
                  (@cleanup_id, @registro_id, @organizacion_id, @catalogo_id, @campo, @archivo, @carpeta, @raiz, @destino, '{AWAITING_DELETE}', 0,
                   CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())
                """,
                [_p(key, ref[key]) for key in ("cleanup_id", "registro_id", "organizacion_id", "catalogo_id", "campo", "archivo",
                                               "carpeta", "raiz", "destino")],
            ).result()

    def _set_state(self, cleanup_id: str, state: str, allowed_from: tuple, attempt: bool = False) -> bool:
        states = ", ".join(f"'{s}'" for s in allowed_from)
        job = _query(
            f"""
            UPDATE `{_table()}`
            SET estado = @estado, intentos = intentos + {1 if attempt else 0}, actualizado = CURRENT_TIMESTAMP()
            WHERE cleanup_id = @cleanup_id AND estado IN ({states})
            """,
            [_p("estado", state), _p("cleanup_id", cleanup_id)],
        )
        job.result()

        return bool(job.num_dml_affected_rows)

    def confirm_deleted(self, refs: list[dict]) -> None:
        for ref in refs:
            self._set_state(ref["cleanup_id"], PENDING, (AWAITING_DELETE,))

    def cancel(self, refs: list[dict]) -> None:
        for ref in refs:
            self._set_state(ref["cleanup_id"], CANCELLED, (AWAITING_DELETE,))

    # --- 2) Mover (idempotente) --------------------------------------------------------------------

    def referenced_elsewhere(self, row: dict) -> bool:
        """True si OTRO registro vivo referencia el mismo archivo en la misma carpeta (mismo catalogo o catalogos hermanos
        de la organizacion que comparten carpeta). Ante cualquier duda tecnica la excepcion sube (no se mueve nada)."""

        organization = catalog_service.get_organization(row["organizacion_id"])

        if not organization:
            raise RuntimeError("organizacion no disponible")

        catalogs = {}

        for active in (True, False):
            for catalog in catalog_service.get_catalogs(row["organizacion_id"], active):
                catalogs[catalog["catalogo_id"]] = catalog

        for catalog in catalogs.values():
            try:
                folder = images_folder(organization, catalog)
            except UnsafeFtpValue:
                continue

            if folder.path != row["carpeta"]:
                continue

            if self._catalog_references(catalog, row["archivo"], row["registro_id"] if catalog["catalogo_id"] == row["catalogo_id"] else None):
                return True

        return False

    def _catalog_references(self, catalog: dict, filename: str, exclude_registro_id) -> bool:
        fields = catalog_service.get_catalog_fields(catalog["catalogo_id"])
        image_fields = [f["nombre_campo"] for f in fields if str(f["tipo"]).upper() == "IMAGEN"]

        if not image_fields:
            return False

        try:
            bq_table = catalog_service.assert_managed_table(catalog, fresh=True)
        except (HTTPException, NotFound):
            return False                               # sin tabla propia (aun no creada / ajena): no hay registros nuestros

        table = catalog_service._table_ref(catalog)
        physical = catalog_service._physical_types(bq_table) if getattr(bq_table, "schema", None) is not None else None

        for field in image_fields:
            if physical is not None and field.upper() not in physical:
                continue                               # campo de la metadata aun sin columna fisica (pendiente de sincronizar): no puede haber referencias, y consultarla daria un 500
            column = catalog_service.validate_identifier(field)
            params = [_p("filename", filename)]
            condition = f"`{column}` = @filename"

            if exclude_registro_id:
                condition += " AND registro_id != @registro_id"
                params.append(_p("registro_id", exclude_registro_id))

            rows = list(bigquery_service.client.query(
                f"SELECT COUNT(*) AS n FROM `{table}` WHERE {condition}",
                job_config=build_job_config(OP_DATA_READ, query_parameters=params, organization_id=catalog.get("organizacion_id"),
                                            catalog_id=catalog.get("catalogo_id")),
            ).result())

            if rows and int(rows[0]["n"]) > 0:
                return True

        return False

    @staticmethod
    def _validated_folder(row: dict) -> OrgFolder:
        """La carpeta guardada debe seguir siendo valida Y pertenecer a la organizacion del registro segun la configuracion
        ACTUAL del servidor (organizaciones.ruta_ftp_base): una fila manipulada hacia otra organizacion no mueve nada."""

        organization = catalog_service.get_organization(row["organizacion_id"])

        if not organization:
            raise RuntimeError("organizacion no disponible")

        if row["raiz"] != organization_root(organization.get("ruta_ftp_base")):
            raise RuntimeError("la carpeta guardada no es de la organizacion del registro")

        return OrgFolder(root=row["raiz"], path=row["carpeta"])

    def process(self, row: dict) -> str:
        """Intenta mover UNA imagen y deja el estado durable. Nunca lanza por el FTPS: devuelve el estado final."""

        cleanup_id = row["cleanup_id"]

        try:
            if self.referenced_elsewhere(row):
                self._set_state(cleanup_id, SKIPPED_SHARED, RETRYABLE, attempt=True)
                return SKIPPED_SHARED

            folder = self._validated_folder(row)                                # A-01: no confia en lo almacenado

            if image_operations.name_reserved(folder, row["archivo"]):          # E3: puede ser ya la foto de un alta sin confirmar
                raise RuntimeError("el nombre lo tiene una operacion en curso")

            outcome = ftp_trash.trash_image(folder, row["archivo"], row["destino"])
            state = MISSING if outcome == ftp_trash.MISSING else COMPLETED
            self._set_state(cleanup_id, state, RETRYABLE, attempt=True)

            return state
        except Exception:
            logger.exception("No se pudo mover una imagen a la papelera (cleanup %s)", cleanup_id)
            emit_error(route="/catalogs/{catalog_id}/records/{registro_id}", method="DELETE")

            try:
                self._set_state(cleanup_id, FAILED, RETRYABLE, attempt=True)
            except Exception:
                logger.exception("No se pudo registrar el fallo de limpieza (cleanup %s)", cleanup_id)

            return FAILED

    def process_all(self, refs: list[dict]) -> dict:
        return {ref["cleanup_id"]: self.process(ref) for ref in refs}

    # --- 3) Reintento desde cualquier instancia (estado en BigQuery) -----------------------------------

    def _record_exists(self, row: dict) -> bool | None:
        """True / False, o None si no se puede saber (se vuelve a intentar despues)."""

        try:
            catalog = catalog_service.get_catalog_any_status(row["catalogo_id"])

            if not catalog:
                return False                            # el catalogo ya no existe: tampoco el registro

            catalog_service.assert_managed_table(catalog, fresh=True)
            rows = list(bigquery_service.client.query(
                f"SELECT 1 AS x FROM `{catalog_service._table_ref(catalog)}` WHERE registro_id = @registro_id LIMIT 1",
                job_config=build_job_config(OP_DATA_READ, query_parameters=[_p("registro_id", row["registro_id"])],
                                            organization_id=row["organizacion_id"], catalog_id=row["catalogo_id"]),
            ).result())

            return bool(rows)
        except Exception:
            return None

    def reconcile_awaiting(self, limit: int = 50) -> dict:
        rows = bigquery_service.query_to_list(
            f"""
            SELECT cleanup_id, registro_id, organizacion_id, catalogo_id
            FROM `{_table()}`
            WHERE estado = '{AWAITING_DELETE}'
              AND creado < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {AWAITING_STALE_MINUTES} MINUTE)
            ORDER BY creado
            LIMIT {int(limit)}
            """
        )
        outcome = {PENDING: 0, CANCELLED: 0, "unknown": 0}

        for row in rows:
            exists = self._record_exists(row)

            if exists is None:
                outcome["unknown"] += 1
            elif exists:
                self._set_state(row["cleanup_id"], CANCELLED, (AWAITING_DELETE,))
                outcome[CANCELLED] += 1
            else:
                self._set_state(row["cleanup_id"], PENDING, (AWAITING_DELETE,))
                outcome[PENDING] += 1

        return outcome

    def process_pending(self, limit: int = 50) -> dict:
        reconciled = self.reconcile_awaiting(limit)
        rows = bigquery_service.query_to_list(
            f"""
            SELECT cleanup_id, registro_id, organizacion_id, catalogo_id, campo, archivo, carpeta, raiz, destino, estado, intentos
            FROM `{_table()}`
            WHERE estado IN ('{PENDING}', '{FAILED}')
            ORDER BY actualizado
            LIMIT {int(limit)}
            """
        )
        results = {COMPLETED: 0, MISSING: 0, SKIPPED_SHARED: 0, FAILED: 0}

        for row in rows:
            results[self.process(row)] += 1

        return {"reconciled": reconciled, "processed": len(rows), **results}


image_cleanup_service = ImageCleanupService()
