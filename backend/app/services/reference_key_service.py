"""CAT-LOOKUP, etapa 1: declaracion y retiro de la llave de referencia de un catalogo origen, con tablas de control por catalogo y por organizacion (§17, §22, §26-§28).

Alcance de la etapa 1: metadata, contrato `referencia` v1 (app/services/reference_keys.py), normalizacion, ciclo de vida de los controles (app/services/reference_control.py) y
PUT /catalogs/{id}/reference-key. SIN campos REFERENCIA, vistas, selector ni interfaz (etapas 2-4).

Reglas que aplica este servicio:
  * Apagado por defecto (REFERENCE_KEYS_ENABLED). Apagado, nada lee ni escribe la metadata nueva y la ruta responde 404 REFERENCE_KEYS_DISABLED.
  * Solo catalogos de tipo normal (modo actual o historico). Un Normal exige «conservar bajas» (`catalogos.conserva_bajas = TRUE`, P1); un Historico usa su unica `clave_negocio`.
    La etapa 1 no activa «conservar bajas» en ningun catalogo ni agrega columnas fisicas.
  * Declarar: valores unicos (por forma normalizada, entre TODAS las filas, activas o inactivas: P3), sin nulos, validos, como maximo 50 000 registros y sin reutilizar valores reservados
    para otra entidad. Comprobacion previa (no autoritativa, da conteos y ejemplos acotados) + transaccion AUTORITATIVA con los controles de organizacion y de catalogo.
  * RESERVA permanente: la primera declaracion fija el campo llave (`catalogos_campos.clave_referencia`: TRUE declarada, FALSE retirada pero reservada, NULL nunca). Retirar no libera
    nada: solo puede volver a declararse el MISMO campo y cada valor reservado sigue atado a su entidad (`catalog_reference_reservations`, foto al declarar y al retirar). Asi una llave
    reservada no puede reutilizarse mediante retiro y posterior declaracion.
  * Retirar: 409 REFERENCE_IN_USE si algun campo REFERENCIA (contrato v1) apunta al catalogo; nunca recrea controles (falla cerrado).
  * Controles: la tabla del catalogo y la de la organizacion se aseguran (creacion idempotente) antes de la primera declaracion. Si ya hubo una llave y su control falta, se falla cerrado
    con REFERENCE_CONTROL_MISSING (auditado) y solo la reparacion de ADMIN lo vuelve a crear.
  * Integridad independiente de E2 (LK-F8): las transacciones son las mismas con IDEMPOTENT_CREATE en off, drain u on.
  * Auditoria sin valores de registros (A-16): declaracion, retiro, rechazos y ciclo de vida de los controles.
"""

import json
import logging

from fastapi import HTTPException
from google.api_core.exceptions import GoogleAPICallError, NotFound
from google.cloud import bigquery

from app.config import settings
from app.services import catalog_vigencia, reference_control as rc, reference_dimensions, reference_keys as rk
from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_REFERENCE_CONTROL, OP_REFERENCE_KEY, build_job_config
from app.utils.sql_identifiers import RETENTION_DDL, quote_column, table_ref as compose_table_ref

logger = logging.getLogger(__name__)

RESERVATIONS_TABLE = "catalog_reference_reservations"
PROTECTED = "PROTEGIDO"                    # misma marca que reference_guard.PROTECTED
CONTROL_RESOURCE = "reference_control"


def enabled() -> bool:
    return bool(getattr(settings, "reference_keys_enabled", False))


def _already_audited(rejection: rk.ReferenceKeyRejection) -> rk.ReferenceKeyRejection:
    """CL-M3: este servicio ya registro el evento del control ausente; el manejador general no lo repite."""

    rejection.audited = True

    return rejection


def require_enabled() -> None:
    if not enabled():
        raise rk.ReferenceKeyRejection(rk.REFERENCE_KEYS_DISABLED)


def schema_present() -> bool:
    """True si la metadata ya esta migrada (`catalogos_campos.clave_referencia` existe). Sin esa columna no puede existir ninguna llave ni reserva, asi que las protecciones no tienen nada
    que proteger. Se cachea con el resto de la metadata. Una tabla ausente equivale a esquema sin migrar; cualquier otro error se propaga (falla cerrado)."""

    from app.utils.cache import metadata_cache

    base = rc.metadata_base()
    key = ("reference_schema", base)
    hit, value = metadata_cache.get(key)

    if hit:
        return value

    try:
        table = bigquery_service.client.get_table(f"{base}.catalogos_campos")
        value = any(getattr(column, "name", None) == "clave_referencia" for column in (table.schema or []))
        # La misma lectura responde si `calculo` existe (CL-10: la lectura de campos de los origenes no repite este `get_table` en frio).
        metadata_cache.set(("calculo_column", f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"), any(getattr(column, "name", None) == "calculo" for column in (table.schema or [])))
    except NotFound:
        value = False

    metadata_cache.set(key, value)

    return value


def guards_active() -> bool:
    """Las PROTECCIONES (estructura del campo llave, eliminacion con referencias, limpieza de controles) no dependen del interruptor: con REFERENCE_KEYS_ENABLED apagado siguen activas
    mientras la metadata migrada pueda contener llaves o referencias. El interruptor solo gobierna declarar, retirar y reparar."""

    return enabled() or schema_present()


def _param(name: str, value, kind: str = "STRING"):
    return bigquery.ScalarQueryParameter(name, kind, value)


class ReferenceKeyService:
    # --- lecturas frescas (sin cache: toda decision de integridad se toma sobre el estado actual) -----------------------------

    def _base(self) -> str:
        return rc.metadata_base()

    def _query(self, sql: str, parameters: list, operation: str = OP_REFERENCE_KEY, **labels) -> list[dict]:
        rows = bigquery_service.client.query(sql, job_config=build_job_config(operation, query_parameters=parameters, **labels)).result()

        return [dict(row.items()) for row in rows]

    def _catalog_state(self, catalog_id: str) -> dict:
        rows = self._query(
            f"""
            SELECT catalogo_id, organizacion_id, activo, proyecto_bigquery, dataset_bigquery, tabla_bigquery,
                   COALESCE(tipo_catalogo, 'normal') AS tipo_catalogo, COALESCE(modo_vigencia, 'actual') AS modo_vigencia,
                   COALESCE(conserva_bajas, FALSE) AS conserva_bajas, COALESCE(borrado_solicitado, FALSE) AS borrado_solicitado, borrado_estado, proteccion_estado
            FROM `{self._base()}.catalogos` WHERE catalogo_id = @catalogo_id LIMIT 1
            """,
            [_param("catalogo_id", catalog_id)],
        )

        if not rows:
            raise HTTPException(status_code=404, detail="Catalogo no encontrado")

        return rows[0]

    def _fields(self, catalog_id: str) -> list[dict]:
        """TODOS los campos del catalogo (activos e inactivos: un campo reservado puede estar inactivo) con `clave_referencia`."""

        from app.services.catalog_service import catalog_service

        calculo = "TO_JSON_STRING(calculo) AS calculo" if catalog_service._has_calculo_column() else "CAST(NULL AS STRING) AS calculo"
        rows = self._query(
            f"""
            SELECT campo_id, nombre_campo, tipo, activo, COALESCE(clave_negocio, FALSE) AS clave_negocio, clave_referencia, {calculo}
            FROM `{self._base()}.catalogos_campos` WHERE catalogo_id = @catalogo_id
            """,
            [_param("catalogo_id", catalog_id)],
        )

        for row in rows:
            raw = row.get("calculo")
            row["calculo"] = json.loads(raw) if isinstance(raw, str) and raw not in ("", "null") else None

        return rows

    # --- lecturas POR LOTE (CL-10, M2): lo que la resolucion de lectura necesita de TODOS los origenes, en una consulta cada una (independiente del numero de referencias) ---

    def _catalog_states(self, catalog_ids) -> dict[str, dict]:
        """Como `_catalog_state` para varios catalogos a la vez. Un catalogo que no existe simplemente no aparece (quien llama decide: falla cerrado)."""

        ids = sorted({str(item) for item in catalog_ids})

        if not ids:
            return {}

        rows = self._query(
            f"""
            SELECT catalogo_id, organizacion_id, activo, proyecto_bigquery, dataset_bigquery, tabla_bigquery,
                   COALESCE(tipo_catalogo, 'normal') AS tipo_catalogo, COALESCE(modo_vigencia, 'actual') AS modo_vigencia,
                   COALESCE(conserva_bajas, FALSE) AS conserva_bajas, COALESCE(borrado_solicitado, FALSE) AS borrado_solicitado, borrado_estado, proteccion_estado
            FROM `{self._base()}.catalogos` WHERE catalogo_id IN UNNEST(@catalogo_ids)
            """,
            [bigquery.ArrayQueryParameter("catalogo_ids", "STRING", ids)],
        )

        return {row["catalogo_id"]: row for row in rows}

    def _fields_many(self, catalog_ids) -> dict[str, list[dict]]:
        """Como `_fields` para varios catalogos a la vez: {catalogo_id: [campos]}. Un catalogo sin campos aparece con lista vacia."""

        from app.services.catalog_service import catalog_service

        ids = sorted({str(item) for item in catalog_ids})

        if not ids:
            return {}

        calculo = "TO_JSON_STRING(calculo) AS calculo" if catalog_service._has_calculo_column() else "CAST(NULL AS STRING) AS calculo"
        rows = self._query(
            f"""
            SELECT catalogo_id, campo_id, nombre_campo, tipo, activo, COALESCE(clave_negocio, FALSE) AS clave_negocio, clave_referencia, {calculo}
            FROM `{self._base()}.catalogos_campos` WHERE catalogo_id IN UNNEST(@catalogo_ids)
            """,
            [bigquery.ArrayQueryParameter("catalogo_ids", "STRING", ids)],
        )
        grouped: dict[str, list[dict]] = {item: [] for item in ids}

        for row in rows:
            raw = row.get("calculo")
            row["calculo"] = json.loads(raw) if isinstance(raw, str) and raw not in ("", "null") else None
            grouped.setdefault(row["catalogo_id"], []).append(row)

        return grouped

    def _organization_has_reserved_key(self, organization_id: str) -> bool:
        rows = self._query(
            f"""
            SELECT COUNT(*) AS n FROM `{self._base()}.catalogos_campos` f JOIN `{self._base()}.catalogos` c ON c.catalogo_id = f.catalogo_id
            WHERE c.organizacion_id = @organizacion_id AND f.clave_referencia IS NOT NULL
            """,
            [_param("organizacion_id", organization_id)],
        )

        return bool(rows) and int(rows[0]["n"]) > 0

    def _incoming_sql(self) -> str:
        """Referencias entrantes: campos con contrato `referencia` v1 que apuntan al catalogo (activos o no: un campo desactivado conserva sus datos). Solo un conteo."""

        fields = f"SELECT COUNT(*) FROM `{self._base()}.catalogos_campos` f WHERE f.referencia IS NOT NULL AND JSON_VALUE(f.referencia, '$.catalogo_id') = @catalogo_id"
        terms = reference_dimensions.sql_terms()

        # CL-F5: los consumidores con expresion SQL cuentan DENTRO de la transaccion (misma consulta, bajo los controles). Sin consumidores el texto es el de siempre.
        return f"{fields}" if not terms else f"SELECT ({fields}) + " + " + ".join(terms)

    def incoming_reference_count(self, catalog_id: str) -> int:
        rows = self._query(f"SELECT ({self._incoming_sql()}) AS n", [_param("catalogo_id", catalog_id)])
        fields = int(rows[0]["n"]) if rows else 0

        # CL-F5: los datos publicados de consumidores externos (lotes de OBJ) cuentan igual que un campo REFERENCIA. Sin consumidores registrados, solo los campos; los que traen SQL ya
        # estan en la consulta, y los demas se suman aqui (comprobacion previa).
        return fields + reference_dimensions.python_total(catalog_id)

    # --- origen -------------------------------------------------------------------------------------------------------------

    def _origin(self, catalog: dict, field: dict) -> dict:
        """Tabla fisica gestionada (A-06) con la columna del campo y su tipo. Expresiones SQL de llave, validez y entidad."""

        from app.services.catalog_service import UnmanagedTableError, catalog_service

        try:
            bq_table = catalog_service.assert_managed_table(catalog, fresh=True)
        except UnmanagedTableError:
            raise
        except HTTPException as error:
            if error.status_code == 404:
                raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_TABLE_MISSING) from None

            raise

        physical = catalog_service._physical_types(bq_table) if bq_table is not None else {}
        key_type = str(field["tipo"]).upper()

        if physical.get(str(field["nombre_campo"]).upper()) != key_type:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_TABLE_MISSING)

        column = quote_column(field["nombre_campo"])
        historic = catalog_vigencia.is_historic(catalog)

        return {
            "table": compose_table_ref(catalog["proyecto_bigquery"], catalog["dataset_bigquery"], catalog["tabla_bigquery"]),
            "key": rk.sql_comparison_key(column, key_type),
            "reservation_key": rk.sql_reservation_key(column, key_type),
            "invalid": rk.sql_invalid_predicate(column, key_type),
            # Entidad duena de la llave: el registro en un Normal; en un Historico la propia clave de negocio (todas sus versiones son la misma entidad).
            "entity": f"CAST({column} AS STRING)" if historic else "registro_id",
            "display": f"CAST({column} AS STRING)",
        }

    def _stats_sql(self, origin: dict) -> str:
        """Conteos de la comprobacion (misma definicion en la precomprobacion y en la transaccion)."""

        base = self._base()

        return f"""
            WITH res AS (SELECT llave_normalizada, entidad FROM `{base}.{RESERVATIONS_TABLE}` WHERE catalogo_id = @catalogo_id),
            o AS (
              SELECT {origin['key']} AS k, {origin['reservation_key']} AS rkey, {origin['entity']} AS e, {origin['invalid']} AS bad, {origin['display']} AS shown
              FROM `{origin['table']}`
            ),
            dup AS (SELECT k, ANY_VALUE(shown) AS shown FROM o WHERE k IS NOT NULL GROUP BY k HAVING COUNT(DISTINCT e) > 1),
            taken AS (
              SELECT o.shown FROM o JOIN res r ON r.llave_normalizada = o.rkey
              WHERE r.entidad != o.e
            )
            SELECT
              (SELECT COUNT(DISTINCT e) FROM o) AS n_rows,
              (SELECT COUNTIF(k IS NULL) FROM o) AS n_null,
              (SELECT COUNTIF(bad) FROM o) AS n_invalid,
              (SELECT COUNT(*) FROM dup) AS n_dup,
              (SELECT COUNT(*) FROM taken) AS n_reserved,
              ARRAY(SELECT shown FROM dup ORDER BY shown LIMIT {rk.MAX_EXAMPLES}) AS dup_examples
        """

    @staticmethod
    def _stats_problem(stats: dict) -> str | None:
        """Primer problema de los datos, en el orden de la transaccion."""

        if int(stats.get("n_invalid") or 0):
            return rk.REFERENCE_KEY_VALUE_INVALID

        if int(stats.get("n_null") or 0):
            return rk.REFERENCE_KEY_NULL

        if int(stats.get("n_dup") or 0):
            return rk.REFERENCE_KEY_NOT_UNIQUE

        if int(stats.get("n_reserved") or 0):
            return rk.REFERENCE_KEY_RESERVED

        if int(stats.get("n_rows") or 0) > rk.MAX_ORIGIN_ROWS:
            return rk.REFERENCE_ORIGIN_TOO_LARGE

        return None

    def _precheck(self, catalog: dict, origin: dict) -> dict:
        rows = self._query(self._stats_sql(origin), [_param("catalogo_id", catalog["catalogo_id"])], organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"])
        stats = rows[0] if rows else {}
        problem = self._stats_problem(stats)

        if problem is not None:
            extra = {}

            if problem == rk.REFERENCE_KEY_NOT_UNIQUE:
                extra = {"count": int(stats["n_dup"]), "examples": rk.safe_examples(stats.get("dup_examples") or [])}
            elif problem == rk.REFERENCE_KEY_NULL:
                extra = {"count": int(stats["n_null"])}
            elif problem == rk.REFERENCE_KEY_VALUE_INVALID:
                extra = {"count": int(stats["n_invalid"])}
            elif problem == rk.REFERENCE_KEY_RESERVED:
                extra = {"count": int(stats["n_reserved"])}
            elif problem == rk.REFERENCE_ORIGIN_TOO_LARGE:
                extra = {"count": int(stats["n_rows"]), "limit": rk.MAX_ORIGIN_ROWS}

            raise rk.ReferenceKeyRejection(problem, **extra)

        return stats

    # --- controles ---------------------------------------------------------------------------------------------------------

    def _audit_control(self, actor: dict, action: AuditAction, control: rc.Control, catalog: dict, outcome=Outcome.SUCCESS, status_code=None) -> None:
        audit_service.event(
            actor, action, outcome=outcome, status_code=status_code, organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"],
            resource_type=CONTROL_RESOURCE, resource_id=control.name, metadata={"scope": control.scope},
        )

    def _ensure_controls(self, actor: dict, catalog: dict, fields: list[dict]) -> tuple[rc.Control, rc.Control]:
        """Asegura los controles ANTES de declarar (§27). Si hubo una llave antes (reserva) y su control falta, falla cerrado: nunca se recrea en silencio."""

        organization = rc.control_for(rc.SCOPE_ORGANIZATION, catalog["organizacion_id"])
        catalog_control = rc.control_for(rc.SCOPE_CATALOG, catalog["catalogo_id"])
        catalog_had_key = any(field.get("clave_referencia") is not None for field in fields)

        for control, had_history in (
            (organization, catalog_had_key or self._organization_has_reserved_key(catalog["organizacion_id"])),
            (catalog_control, catalog_had_key),
        ):
            if had_history:
                if not rc.exists(control):
                    self._audit_control(actor, AuditAction.REFERENCE_CONTROL_MISSING, control, catalog, outcome=Outcome.REJECTED, status_code=409)
                    raise _already_audited(rk.ReferenceKeyRejection(rk.REFERENCE_CONTROL_MISSING))

                continue

            if rc.ensure(control, organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"]):
                self._audit_control(actor, AuditAction.REFERENCE_CONTROL_CREATED, control, catalog)

        return organization, catalog_control

    def _existing_controls(self, actor: dict, catalog: dict) -> tuple[rc.Control, rc.Control]:
        """Controles que YA deben existir (retiro): ausentes -> REFERENCE_CONTROL_MISSING auditado, sin crearlos."""

        organization = rc.control_for(rc.SCOPE_ORGANIZATION, catalog["organizacion_id"])
        catalog_control = rc.control_for(rc.SCOPE_CATALOG, catalog["catalogo_id"])

        for control in (organization, catalog_control):
            if not rc.exists(control):
                self._audit_control(actor, AuditAction.REFERENCE_CONTROL_MISSING, control, catalog, outcome=Outcome.REJECTED, status_code=409)
                raise _already_audited(rk.ReferenceKeyRejection(rk.REFERENCE_CONTROL_MISSING))

        return organization, catalog_control

    def repair_controls(self, catalog_id: str, actor: dict) -> dict:
        """Accion de ADMIN auditada (§27): vuelve a ejecutar la creacion idempotente de los controles del catalogo y de su organizacion. Una tabla presente sin fila recibe su fila; una
        tabla con mas de una fila no se toca (requiere revision: las transacciones fallan cerrado mientras tanto)."""

        require_enabled()
        catalog = self._catalog_state(catalog_id)

        if not catalog.get("activo") or catalog.get("borrado_solicitado"):
            raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_CATALOG_UNSUPPORTED)

        repaired, intact = [], []

        for control in (rc.control_for(rc.SCOPE_ORGANIZATION, catalog["organizacion_id"]), rc.control_for(rc.SCOPE_CATALOG, catalog_id)):
            rows = self._control_rows(control)

            if rows is None:
                rc.ensure(control, organization_id=catalog["organizacion_id"], catalog_id=catalog_id)
                repaired.append(control.scope)
                self._audit_control(actor, AuditAction.REFERENCE_CONTROL_REPAIRED, control, catalog)
            elif rows == 0:
                bigquery_service.client.query(
                    f"INSERT INTO `{rc.table_path(control)}` (scope_id, version, updated_at) SELECT @scope_id, 0, CURRENT_TIMESTAMP() "
                    f"FROM (SELECT 1) WHERE NOT EXISTS (SELECT 1 FROM `{rc.table_path(control)}`)",
                    job_config=build_job_config(OP_REFERENCE_CONTROL, query_parameters=[_param("scope_id", control.identifier)], kind="dml"),
                ).result()
                repaired.append(control.scope)
                self._audit_control(actor, AuditAction.REFERENCE_CONTROL_REPAIRED, control, catalog)
            elif rows == 1:
                intact.append(control.scope)
            else:
                self._audit_control(actor, AuditAction.REFERENCE_CONTROL_MISSING, control, catalog, outcome=Outcome.FAILURE, status_code=409)
                raise _already_audited(rk.ReferenceKeyRejection(rk.REFERENCE_CONTROL_MISSING, reason="unexpected_rows"))

        return {"status": "ok", "catalogo_id": catalog_id, "reparados": repaired, "intactos": intact}

    def _control_rows(self, control: rc.Control) -> int | None:
        try:
            rows = self._query(f"SELECT COUNT(*) AS n FROM `{rc.table_path(control)}`", [], operation=OP_REFERENCE_CONTROL)
        except GoogleAPICallError as error:
            if not rc.is_missing_table(error):
                raise

            return None

        return int(rows[0]["n"]) if rows else 0

    # --- declaracion y retiro ----------------------------------------------------------------------------------------------

    def _reservation_insert(self, origin: dict) -> str:
        base = self._base()

        return f"""
          INSERT INTO `{base}.{RESERVATIONS_TABLE}` (catalogo_id, campo_id, llave_normalizada, entidad, reservada_en)
          SELECT @catalogo_id, @campo_id, s.rkey, s.e, CURRENT_TIMESTAMP()
          FROM (SELECT DISTINCT {origin['reservation_key']} AS rkey, {origin['entity']} AS e FROM `{origin['table']}` WHERE {origin['key']} IS NOT NULL) s
          LEFT JOIN (SELECT llave_normalizada, entidad FROM `{base}.{RESERVATIONS_TABLE}` WHERE catalogo_id = @catalogo_id) r
            ON r.llave_normalizada = s.rkey AND r.entidad = s.e
          WHERE r.llave_normalizada IS NULL;
"""

    def declaration_script(self, organization: rc.Control, catalog_control: rc.Control, origin: dict, historic: bool) -> str:
        """Transaccion AUTORITATIVA de declaracion. Orden: controles (organizacion, catalogo) -> re-comprobar catalogo, campo y reserva -> datos -> marcar la llave -> foto de reservas."""

        base = self._base()
        retention = "TRUE" if historic else "COALESCE(c.conserva_bajas, FALSE) = TRUE"
        historic_key = (
            f"AND (SELECT COUNT(*) FROM `{base}.catalogos_campos` k WHERE k.catalogo_id = @catalogo_id AND k.activo = TRUE AND COALESCE(k.clave_negocio, FALSE) = TRUE) = 1 "
            f"AND COALESCE(f.clave_negocio, FALSE) = TRUE"
        ) if historic else ""

        return f"""
          DECLARE n_rows INT64 DEFAULT 0;
          DECLARE n_null INT64 DEFAULT 0;
          DECLARE n_invalid INT64 DEFAULT 0;
          DECLARE n_dup INT64 DEFAULT 0;
          DECLARE n_reserved INT64 DEFAULT 0;

          BEGIN TRANSACTION;
{rc.lock_steps(organization, [catalog_control])}
          IF NOT EXISTS (
            SELECT 1 FROM `{base}.catalogos` c
            WHERE c.catalogo_id = @catalogo_id AND c.activo = TRUE AND COALESCE(c.borrado_solicitado, FALSE) = FALSE AND COALESCE(c.tipo_catalogo, 'normal') = 'normal'
              AND c.proyecto_bigquery = @proyecto AND c.dataset_bigquery = @dataset AND c.tabla_bigquery = @tabla
          ) THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_TARGET_INVALID}';
          END IF;

          IF NOT EXISTS (SELECT 1 FROM `{base}.catalogos` c WHERE c.catalogo_id = @catalogo_id AND {retention}) THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_KEY_REQUIRES_RETENTION}';
          END IF;

          IF NOT EXISTS (SELECT 1 FROM `{base}.catalogos` c WHERE c.catalogo_id = @catalogo_id AND c.proteccion_estado = '{PROTECTED}') THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_PROTECTION_REQUIRED}';
          END IF;

          IF NOT EXISTS (
            SELECT 1 FROM `{base}.catalogos_campos` f
            WHERE f.catalogo_id = @catalogo_id AND f.campo_id = @campo_id AND f.activo = TRUE AND f.tipo = @tipo AND f.nombre_campo = @nombre_campo
              {historic_key}
          ) THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_TARGET_INVALID}';
          END IF;

          IF EXISTS (SELECT 1 FROM `{base}.catalogos_campos` f WHERE f.catalogo_id = @catalogo_id AND f.clave_referencia IS NOT NULL AND f.campo_id != @campo_id) THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_KEY_RESERVED}';
          END IF;

          SET (n_rows, n_null, n_invalid, n_dup, n_reserved) = (
            SELECT AS STRUCT s.n_rows, s.n_null, s.n_invalid, s.n_dup, s.n_reserved FROM ({self._stats_sql(origin)}) s
          );

          IF n_invalid > 0 THEN RAISE USING MESSAGE = '{rk.REFERENCE_KEY_VALUE_INVALID}'; END IF;
          IF n_null > 0 THEN RAISE USING MESSAGE = '{rk.REFERENCE_KEY_NULL}'; END IF;
          IF n_dup > 0 THEN RAISE USING MESSAGE = '{rk.REFERENCE_KEY_NOT_UNIQUE}'; END IF;
          IF n_reserved > 0 THEN RAISE USING MESSAGE = '{rk.REFERENCE_KEY_RESERVED}'; END IF;
          IF n_rows > {rk.MAX_ORIGIN_ROWS} THEN RAISE USING MESSAGE = '{rk.REFERENCE_ORIGIN_TOO_LARGE}'; END IF;

          UPDATE `{base}.catalogos_campos` SET clave_referencia = TRUE, fecha_actualizacion = CURRENT_TIMESTAMP()
          WHERE catalogo_id = @catalogo_id AND campo_id = @campo_id AND activo = TRUE;

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_TARGET_INVALID}';
          END IF;
{self._reservation_insert(origin)}
          COMMIT TRANSACTION;
"""

    def withdrawal_script(self, organization: rc.Control, catalog_control: rc.Control, origin: dict) -> str:
        """Transaccion de retiro: controles -> sigue declarada -> sin referencias entrantes -> foto de reservas -> FALSE (reservada, nunca NULL)."""

        base = self._base()

        return f"""
          BEGIN TRANSACTION;
{rc.lock_steps(organization, [catalog_control])}
          IF NOT EXISTS (
            SELECT 1 FROM `{base}.catalogos_campos` f WHERE f.catalogo_id = @catalogo_id AND f.campo_id = @campo_id AND f.clave_referencia = TRUE
          ) THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_KEY_NOT_DECLARED}';
          END IF;

          IF ({self._incoming_sql()}) > 0 THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_IN_USE}';
          END IF;
{self._reservation_insert(origin)}
          UPDATE `{base}.catalogos_campos` SET clave_referencia = FALSE, fecha_actualizacion = CURRENT_TIMESTAMP()
          WHERE catalogo_id = @catalogo_id AND campo_id = @campo_id AND clave_referencia = TRUE;

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{rk.REFERENCE_TARGET_INVALID}';
          END IF;

          COMMIT TRANSACTION;
"""

    def _audit_rejection(self, actor: dict, action: AuditAction, catalog: dict | None, catalog_id: str, error: rk.ReferenceKeyRejection, campo_id: str | None) -> None:
        detail = error.detail if isinstance(error.detail, dict) else {}
        audit_service.event(
            actor, action, outcome=Outcome.REJECTED, status_code=error.status_code,
            organization_id=(catalog or {}).get("organizacion_id"), catalog_id=catalog_id,
            metadata={"code": error.code, "campo_id": campo_id, "count": detail.get("count")},
        )

    def set_reference_key(self, catalog_id: str, body, actor: dict) -> dict:
        """PUT /catalogs/{id}/reference-key. `{"campo_id": <id>}` declara (o vuelve a declarar el campo reservado); `{"campo_id": null}` retira. Idempotente: declarar la llave ya declarada
        no cambia nada."""

        require_enabled()
        campo_id = rk.parse_request(body)
        catalog = None
        action = AuditAction.REFERENCE_KEY_DECLARED if campo_id is not None else AuditAction.REFERENCE_KEY_WITHDRAWN

        try:
            catalog = self._catalog_state(catalog_id)

            if not catalog.get("activo") or catalog.get("borrado_solicitado") or catalog.get("tipo_catalogo") != "normal":
                raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_CATALOG_UNSUPPORTED)

            fields = self._fields(catalog_id)
            declared = next((field for field in fields if field.get("clave_referencia") is True), None)
            reserved = next((field for field in fields if field.get("clave_referencia") is not None), None)

            if campo_id is None:
                return self._withdraw(catalog, declared, actor)

            if declared is not None and declared["campo_id"] == campo_id:
                return {"status": "ok", "catalogo_id": catalog_id, "campo_id": campo_id, "declarada": True, "sin_cambios": True}

            if reserved is not None and reserved["campo_id"] != campo_id:
                raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_RESERVED)

            return self._declare(catalog, fields, campo_id, reserved is not None, actor)
        except rk.ReferenceKeyRejection as error:
            if error.code != rk.REFERENCE_KEYS_DISABLED:
                self._audit_rejection(actor, action, catalog, catalog_id, error, campo_id)

            raise

    def _declare(self, catalog: dict, fields: list[dict], campo_id: str, redeclaration: bool, actor: dict) -> dict:
        historic = catalog_vigencia.is_historic(catalog)
        active = [field for field in fields if field.get("activo")]
        field = next((item for item in fields if item["campo_id"] == campo_id), None)
        problem = rk.field_problem(field, historic=historic, fields=active)

        if problem is not None:
            raise rk.ReferenceKeyRejection(problem)

        if not historic and not catalog.get("conserva_bajas"):
            raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_REQUIRES_RETENTION)

        # ADR-LK-002: solo un catalogo YA protegido puede declarar; asi ninguna escritura sin control queda planificada cuando aparece la llave.
        if catalog.get("proteccion_estado") != PROTECTED:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_PROTECTION_REQUIRED)

        origin = self._origin(catalog, field)
        stats = self._precheck(catalog, origin)
        organization, catalog_control = self._ensure_controls(actor, catalog, fields)
        script = self.declaration_script(organization, catalog_control, origin, historic)

        rc.run_transaction(
            script,
            [
                _param("catalogo_id", catalog["catalogo_id"]), _param("campo_id", campo_id), _param("tipo", str(field["tipo"])), _param("nombre_campo", field["nombre_campo"]),
                _param("proyecto", catalog["proyecto_bigquery"]), _param("dataset", catalog["dataset_bigquery"]), _param("tabla", catalog["tabla_bigquery"]),
            ],
            organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"],
        )
        self._invalidate()
        audit_service.event(
            actor, AuditAction.REFERENCE_KEY_DECLARED, organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"], field=field["nombre_campo"],
            metadata={"campo_id": campo_id, "tipo": str(field["tipo"]).upper(), "redeclaracion": redeclaration, "registros": int(stats.get("n_rows") or 0)},
        )

        return {"status": "ok", "catalogo_id": catalog["catalogo_id"], "campo_id": campo_id, "declarada": True, "redeclaracion": redeclaration}

    def _withdraw(self, catalog: dict, declared: dict | None, actor: dict) -> dict:
        if declared is None:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_NOT_DECLARED)

        incoming = self.incoming_reference_count(catalog["catalogo_id"])

        if incoming:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_IN_USE, count=incoming)

        origin = self._origin(catalog, declared)
        organization, catalog_control = self._existing_controls(actor, catalog)

        rc.run_transaction(
            self.withdrawal_script(organization, catalog_control, origin),
            [_param("catalogo_id", catalog["catalogo_id"]), _param("campo_id", declared["campo_id"])],
            organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"],
        )
        self._invalidate()
        audit_service.event(
            actor, AuditAction.REFERENCE_KEY_WITHDRAWN, organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"], field=declared["nombre_campo"],
            metadata={"campo_id": declared["campo_id"], "reservada": True},
        )

        return {"status": "ok", "catalogo_id": catalog["catalogo_id"], "campo_id": declared["campo_id"], "declarada": False, "reservada": True}

    @staticmethod
    def _invalidate() -> None:
        from app.utils.cache import metadata_cache

        metadata_cache.clear()

    # --- «conservar bajas» en un catalogo que ya existe --------------------------------------------------------------------

    def enable_retention(self, catalog_id: str, actor: dict) -> dict:
        """POST /catalogs/{id}/retention. Deja el catalogo como si hubiera nacido con «conservar bajas»: controles, columnas de baja y modo protegido. No se puede desactivar.
        Las filas existentes quedan activas (`_activo` NULL). Una escritura que ya iba en curso puede terminar sin las guardas: conviene activarlo sin capturas abiertas."""

        if not schema_present():
            raise HTTPException(status_code=409, detail="Conservar registros dados de baja aún no está disponible en este entorno.")

        catalog = self._catalog_state(catalog_id)

        if not catalog.get("activo") or catalog.get("borrado_solicitado") or catalog.get("borrado_estado"):
            raise HTTPException(status_code=409, detail="El catálogo está inactivo o en proceso de eliminación.")

        if catalog.get("tipo_catalogo") != "normal" or catalog_vigencia.is_historic(catalog):
            raise HTTPException(status_code=400, detail="Conservar registros dados de baja solo aplica a catálogos normales (un histórico ya conserva su historial).")

        if catalog.get("conserva_bajas") and catalog.get("proteccion_estado") == PROTECTED:
            return {"status": "ok", "catalogo_id": catalog_id, "conserva_bajas": True, "sin_cambios": True}

        if catalog.get("proteccion_estado") not in (None, PROTECTED):
            raise rk.ReferenceKeyRejection(rk.REFERENCE_PROTECTION_PENDING)

        fields = self._fields(catalog_id)

        # La vista `__calc` enumera columnas: activar las bajas con campos calculados la dejaria sin las columnas de estado.
        if any(field.get("activo") and field.get("calculo") not in (None, "", "null") for field in fields):
            raise HTTPException(status_code=409, detail="Este catálogo tiene campos calculados: todavía no se puede activar en él.")

        self._ensure_controls(actor, catalog, fields)
        self._add_retention_columns(catalog)

        rows = self._query(
            f"""
            UPDATE `{self._base()}.catalogos`
            SET conserva_bajas = TRUE, proteccion_estado = '{PROTECTED}', fecha_actualizacion = CURRENT_TIMESTAMP()
            WHERE catalogo_id = @catalogo_id AND activo = TRUE AND borrado_estado IS NULL
            """,
            [_param("catalogo_id", catalog_id)],
        )
        del rows
        self._invalidate()
        audit_service.event(actor, AuditAction.RETENTION_ENABLED, organization_id=catalog["organizacion_id"], catalog_id=catalog_id)

        return {"status": "ok", "catalogo_id": catalog_id, "conserva_bajas": True, "sin_cambios": False}

    def _add_retention_columns(self, catalog: dict) -> None:
        """Columnas de baja en la tabla fisica ANTES de marcar el catalogo (las lecturas filtran por ellas). Sin tabla todavia, `create_physical_table` ya las incluira."""

        from app.services.catalog_service import UnmanagedTableError, catalog_service

        table = catalog_service._fetch_table(catalog_service._table_ref(catalog))

        if table is None:
            return

        if not catalog_service._is_managed(table, catalog):
            raise UnmanagedTableError()

        physical = catalog_service._physical_types(table)
        missing = [(name, ddl) for name, ddl in RETENTION_DDL if name.upper() not in physical]

        if missing:
            columns = ", ".join(f"ADD COLUMN IF NOT EXISTS {quote_column(name)} {ddl}" for name, ddl in missing)
            bigquery_service.execute_query(f"ALTER TABLE `{catalog_service._table_ref(catalog)}` {columns}")

    # --- salida del modo protegido (opcion B) -------------------------------------------------------------------------------

    def disable_protection(self, catalog_id: str, actor: dict) -> dict:
        """DELETE /catalogs/{id}/reference-protection. SOLO SUPER_ADMIN, auditado. No depende del interruptor (un Historico nace protegido aunque este apagado). Conserva reservas y controles:
        un catalogo con llave RETIRADA sigue escribiendo bajo su control. Idempotente: sin proteccion no cambia nada."""

        if not actor.get("is_super_admin"):
            raise HTTPException(status_code=403, detail="Requiere rol SUPER_ADMIN")

        if not schema_present():
            raise rk.ReferenceKeyRejection(rk.REFERENCE_KEYS_DISABLED)

        catalog = None

        try:
            catalog = self._catalog_state(catalog_id)
            state = catalog.get("proteccion_estado")

            if state is None:
                return {"status": "ok", "catalogo_id": catalog_id, "protegido": False, "sin_cambios": True}

            if state != PROTECTED:
                raise rk.ReferenceKeyRejection(rk.REFERENCE_PROTECTION_PENDING)

            if not catalog.get("activo") or catalog.get("borrado_solicitado") or catalog.get("borrado_estado"):
                raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_CATALOG_UNSUPPORTED)

            inactive_table = self._inactive_table(catalog)
            self._assert_unprotectable(catalog, inactive_table)
            organization, _ = self._existing_controls(actor, catalog)

            from app.services import reference_guard as rg

            script = rg.unprotect_script(catalog_id, organization.identifier, inactive_table)
            rg.execute(script, lambda: build_job_config(
                OP_REFERENCE_KEY, query_parameters=[], kind="dml", organization_id=catalog["organizacion_id"], catalog_id=catalog_id,
            ))
        except rk.ReferenceKeyRejection as error:
            self._audit_rejection(actor, AuditAction.REFERENCE_PROTECTION_DISABLED, catalog, catalog_id, error, None)
            raise
        except Exception:
            # Resultado no confirmado (p. ej. respuesta perdida): queda constancia del intento; el estado se consulta repitiendo la operacion.
            audit_service.event(actor, AuditAction.REFERENCE_PROTECTION_DISABLED, outcome=Outcome.FAILURE, status_code=500,
                                organization_id=(catalog or {}).get("organizacion_id"), catalog_id=catalog_id)
            raise

        self._invalidate()
        audit_service.event(
            actor, AuditAction.REFERENCE_PROTECTION_DISABLED, organization_id=catalog["organizacion_id"], catalog_id=catalog_id,
            metadata={"estado_anterior": PROTECTED, "reservas_conservadas": True},
        )

        return {"status": "ok", "catalogo_id": catalog_id, "protegido": False, "sin_cambios": False}

    def _inactive_table(self, catalog: dict) -> str | None:
        """Tabla de un Normal con columna de estado (puede tener registros dados de baja), o None. Un fallo de lectura impide desproteger."""

        if catalog_vigencia.is_historic(catalog):
            return None

        from app.services import reference_guard as rg
        from app.services.catalog_service import catalog_service

        if not rg._has_column(catalog, "_activo"):
            return None

        catalog_service.assert_managed_table(catalog, fresh=True)

        return compose_table_ref(catalog["proyecto_bigquery"], catalog["dataset_bigquery"], catalog["tabla_bigquery"])

    def _assert_unprotectable(self, catalog: dict, inactive_table: str | None) -> None:
        """Comprobacion PREVIA, solo para informar que lo impide (conteos propios). La garantia esta dentro de la transaccion."""

        base = self._base()
        inactive = f"(SELECT COUNT(*) FROM `{inactive_table}` t WHERE t.`_activo` = FALSE)" if inactive_table else "0"
        rows = self._query(
            f"SELECT (SELECT COUNT(*) FROM `{base}.catalogos_campos` f WHERE f.catalogo_id = @catalogo_id AND f.clave_referencia = TRUE) AS llaves, "
            f"(SELECT COUNT(*) FROM `{base}.catalogos_campos` f WHERE f.catalogo_id = @catalogo_id AND f.referencia IS NOT NULL) AS salientes, "
            f"({self._incoming_sql()}) AS entrantes, {inactive} AS inactivos",
            [_param("catalogo_id", catalog["catalogo_id"])],
            organization_id=catalog["organizacion_id"], catalog_id=catalog["catalogo_id"],
        )
        found = {name: int((rows[0] if rows else {}).get(name) or 0) for name in ("llaves", "salientes", "entrantes", "inactivos")}

        if not rows or any(found.values()):
            raise rk.ReferenceKeyRejection(rk.REFERENCE_UNPROTECT_BLOCKED, **found)

    # --- protecciones fuera de la declaracion ---------------------------------------------------------------------------------

    def assert_field_change_allowed(self, catalog_id: str, campo_id: str) -> None:
        """Un campo llave (declarado o reservado) no se desactiva ni cambia de tipo (ADR-LK-001, proteccion de estructura). Activa con la metadata migrada, aunque el interruptor este apagado."""

        if not guards_active():
            return

        field = next((item for item in self._fields(catalog_id) if item["campo_id"] == campo_id), None)

        if field is not None and field.get("clave_referencia") is not None:
            raise rk.ReferenceKeyRejection(
                rk.REFERENCE_KEY_RESERVED, "El campo es la llave de referencia (declarada o reservada) del catálogo: no puede desactivarse ni cambiar de tipo.",
            )

    def assert_catalog_deletable(self, catalog_id: str) -> None:
        """P5: la eliminacion definitiva se bloquea con referencias entrantes (solo un conteo, sin datos de los destinos). Activa con la metadata migrada, aunque el interruptor este apagado."""

        if not guards_active():
            return

        incoming = self.incoming_reference_count(catalog_id)

        if incoming:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_IN_USE, count=incoming)

    def delete_catalog_controls(self, catalog_id: str, organization_id: str | None, emit=None) -> bool:
        """Paso de limpieza del plan de eliminacion definitiva (despues de la fase fisica): elimina la tabla de control del catalogo y sus reservas. El control de la organizacion se conserva.
        Devuelve True si la tabla existia. Activa con la metadata migrada, aunque el interruptor este apagado."""

        if not guards_active():
            return False

        control = rc.control_for(rc.SCOPE_CATALOG, catalog_id)
        existed = self._control_rows(control) is not None

        bigquery_service.client.query(rc.drop_statement(control), job_config=build_job_config(OP_REFERENCE_CONTROL, kind="ddl", catalog_id=catalog_id)).result()
        bigquery_service.client.query(
            f"DELETE FROM `{self._base()}.{RESERVATIONS_TABLE}` WHERE catalogo_id = @catalogo_id",
            job_config=build_job_config(OP_REFERENCE_CONTROL, query_parameters=[_param("catalogo_id", catalog_id)], kind="dml", catalog_id=catalog_id),
        ).result()

        if existed and emit is not None:
            # `emit` es la auditoria del plan de eliminacion (actor = aprobador de la sesion, catalogo ya fijado).
            emit(AuditAction.REFERENCE_CONTROL_DELETED.value, organization_id=organization_id, resource_type=CONTROL_RESOURCE, resource_id=control.name, metadata={"scope": control.scope})

        return existed


reference_key_service = ReferenceKeyService()
