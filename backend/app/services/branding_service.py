"""Logo por organizacion (docs/logos-organizacion.md).

* Archivo: FTPS, `<ruta_ftp_base>/_branding/logo.<ext>` (`branding_storage`). Nada de Base64 en BigQuery, GCS ni el filesystem de Railway.
* Referencia: `catalog_manager.organizaciones.logo_ruta` (INTERNAL_ONLY), RELATIVA: `_branding/logo.webp`. Nunca sale del backend: el navegador solo recibe los bytes de la imagen.
* Autorizacion: la decide la ruta con `authorize_organization` (la misma matriz de siempre); aqui no se vuelve a decidir ni se confia en la organizacion que mande el cliente.
* Un fallo del FTPS nunca se muestra al cliente (ni host, ni rutas, ni la respuesta del servidor): mensaje generico y detalle solo en el log.
"""

import hashlib
import logging
from dataclasses import dataclass

from fastapi import HTTPException
from google.cloud import bigquery

from app.config import settings
from app.services import branding_storage as storage_module
from app.services.audit_service import AuditAction, audit_service
from app.services.bigquery_service import bigquery_service
from app.services.ftp_service import UnsafeFtpValue
from app.services.image_service import MULTIPART_OVERHEAD
from app.utils.cache import TTLCache
from app.utils.ops_events import emit_error

logger = logging.getLogger(__name__)

# Un logo no necesita 5 MB: 2 MB (tambien tras recodificar). El resto de limites de imagen (dimensiones, pixeles, firma real) son los de image_service.
LOGO_MAX_BYTES = 2 * 1024 * 1024
LOGO_MAX_REQUEST_SIZE = LOGO_MAX_BYTES + MULTIPART_OVERHEAD

FORMAT_EXTENSION = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}

# PERF-5: el logo se pedia en cada carga de pagina (una consulta BigQuery y una descarga FTPS, ~1-2 s, incluso para
# responder 304). Se guarda en memoria por organizacion; subir o quitar el logo lo invalida en este proceso. El
# vencimiento acota el desfase si la referencia cambia por fuera de la API (hay una sola instancia).
LOGO_CACHE_SECONDS = 600
LOGO_CACHE_MAX_ENTRIES = 32                    # hasta 2 MB cada uno: 64 MB en el peor caso

MSG_NOT_FOUND_ORG = "Organización no encontrada"
MSG_NOT_CONFIGURED = "La organización no tiene logo."
MSG_FILE_NOT_FOUND = "No se encontró el logo de la organización."
MSG_UNAVAILABLE = "El logo no está disponible por ahora."
MSG_NO_STORAGE = "La organización no tiene almacenamiento de imágenes configurado."
MSG_SAVE_FAILED = "No fue posible guardar el logo de la organización."
MSG_REMOVE_FAILED = "No fue posible quitar el logo de la organización."


def fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


@dataclass(frozen=True)
class LogoFile:
    data: bytes
    content_type: str
    etag: str


# Columna para el listado de organizaciones: dice si hay logo sin traer la referencia (la web no pide un logo inexistente).
HAS_LOGO_COLUMN = "IFNULL(logo_ruta, '') != '' AS tiene_logo"


class LogoRepository:
    """Toda consulta es parametrizada. Solo organizaciones activas."""

    @staticmethod
    def _table() -> str:
        return f"`{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones`"

    def get(self, organization_id: str) -> dict | None:
        rows = bigquery_service.client.query(
            f"SELECT organizacion_id, ruta_ftp_base, logo_ruta FROM {self._table()} WHERE organizacion_id = @org AND activo = TRUE LIMIT 1",
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("org", "STRING", organization_id)]),
        ).result()

        for row in rows:
            return dict(row.items())

        return None

    def set_logo(self, organization_id: str, reference: str | None) -> None:
        bigquery_service.client.query(
            f"UPDATE {self._table()} SET logo_ruta = @ref WHERE organizacion_id = @org AND activo = TRUE",
            job_config=bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter("ref", "STRING", reference),
                    bigquery.ScalarQueryParameter("org", "STRING", organization_id),
                ]
            ),
        ).result()


class BrandingService:
    def __init__(self, repository=None, storage=None, ftp=None):
        self.repo = repository or LogoRepository()
        self.storage = storage or storage_module
        self.ftp = ftp                                  # None = el ftp_service real (las pruebas inyectan uno falso)
        self._logos = TTLCache(default_ttl=LOGO_CACHE_SECONDS, max_entries=LOGO_CACHE_MAX_ENTRIES)

    # --- helpers -----------------------------------------------------------------------------------

    def _organization(self, organization_id: str) -> dict:
        row = self.repo.get(organization_id)

        if row is None:
            raise fail(404, "ORGANIZATION_NOT_FOUND", MSG_NOT_FOUND_ORG)

        return row

    def _folder(self, row: dict):
        base = row.get("ruta_ftp_base")

        if not base:
            raise fail(400, "LOGO_STORAGE_NOT_CONFIGURED", MSG_NO_STORAGE)

        try:
            return self.storage.branding_folder(base)
        except UnsafeFtpValue:
            logger.warning("La ruta FTP base de la organizacion %s no es valida para el logo", row.get("organizacion_id"))

            raise fail(400, "LOGO_STORAGE_NOT_CONFIGURED", MSG_NO_STORAGE)

    def _previous_filename(self, row: dict) -> str | None:
        try:
            return self.storage.parse_logo_ref(row.get("logo_ruta")) if row.get("logo_ruta") else None
        except UnsafeFtpValue:
            logger.warning("Referencia de logo no valida en la organizacion %s", row.get("organizacion_id"))

            return None

    # --- lectura -------------------------------------------------------------------------------------

    def read(self, organization_id: str) -> LogoFile:
        hit, cached = self._logos.get(organization_id)

        if hit:
            if cached is None:
                raise fail(404, "LOGO_NOT_CONFIGURED", MSG_NOT_CONFIGURED)

            return cached

        generation = self._logos.generation
        logo = self._read_uncached(organization_id, generation)
        self._logos.set_if_current(organization_id, logo, generation)

        return logo

    def _read_uncached(self, organization_id: str, generation: int) -> LogoFile:
        row = self._organization(organization_id)

        if not row.get("logo_ruta"):
            self._logos.set_if_current(organization_id, None, generation)

            raise fail(404, "LOGO_NOT_CONFIGURED", MSG_NOT_CONFIGURED)

        filename = self._previous_filename(row)

        if filename is None or not row.get("ruta_ftp_base"):
            raise fail(404, "LOGO_NOT_FOUND", MSG_FILE_NOT_FOUND)

        try:
            folder = self.storage.branding_folder(row["ruta_ftp_base"])
        except UnsafeFtpValue:
            raise fail(404, "LOGO_NOT_FOUND", MSG_FILE_NOT_FOUND)

        try:
            data = self.storage.read_logo(folder, filename, LOGO_MAX_BYTES, service=self.ftp)
        except Exception:
            # FTPS caido, rechazo del servidor, ruta invalida...: el detalle solo va al log; el cliente recibe un 503 generico y la interfaz usa el logo general.
            logger.exception("No se pudo leer el logo de la organizacion %s", organization_id)
            emit_error(route="/organizations/{organization_id}/logo", method="GET")

            raise fail(503, "LOGO_UNAVAILABLE", MSG_UNAVAILABLE)

        if data is None:
            # Inconsistencia (hay referencia pero no archivo): se registra y NO se borra la referencia desde un GET.
            logger.warning("logo_ruta existe pero el archivo no esta en el FTPS (organizacion %s)", organization_id)

            raise fail(404, "LOGO_NOT_FOUND", MSG_FILE_NOT_FOUND)

        return LogoFile(data, self.storage.content_type_of(filename), f'"{hashlib.sha256(data).hexdigest()[:32]}"')

    # --- alta / reemplazo --------------------------------------------------------------------------

    def save(self, actor: dict, organization_id: str, content: bytes, extension: str) -> dict:
        """`content` ya viene validado y recodificado (image_service). El nombre fisico lo genera el servidor."""

        row = self._organization(organization_id)
        folder = self._folder(row)
        filename = self.storage.logo_filename(extension)
        previous = self._previous_filename(row)

        # 1) subir el archivo nuevo; 2) confirmar la referencia; 3) limpiar los de otra extension. La organizacion nunca se queda sin logo por un paso posterior.
        try:
            self.storage.store_logo(folder, filename, content, service=self.ftp)
        except Exception:
            logger.exception("No se pudo subir el logo de la organizacion %s", organization_id)
            emit_error(route="/organizations/{organization_id}/logo", method="PUT")

            raise fail(502, "LOGO_SAVE_FAILED", MSG_SAVE_FAILED)

        try:
            self.repo.set_logo(organization_id, self.storage.logo_ref(filename))
        except Exception:
            logger.exception("No se pudo guardar la referencia del logo de la organizacion %s", organization_id)
            emit_error(route="/organizations/{organization_id}/logo", method="PUT")

            # Si el archivo nuevo no reemplazo a uno con el mismo nombre, se retira para no dejar un huerfano.
            self._sweep(folder, keep=previous, organization_id=organization_id)

            raise fail(500, "LOGO_SAVE_FAILED", MSG_SAVE_FAILED)
        finally:
            self._logos.clear()                         # el archivo pudo cambiar aunque la referencia no

        self._sweep(folder, keep=filename, organization_id=organization_id)

        audit_service.event(
            actor,
            AuditAction.ORG_LOGO_CHANGED,
            organization_id=organization_id,
            metadata={"extension": extension, "size_bytes": len(content), "replaced": previous is not None},
        )

        return {"status": "ok", "message": "Logo actualizado correctamente"}

    # --- quitar ---------------------------------------------------------------------------------------

    def remove(self, actor: dict, organization_id: str) -> dict:
        row = self._organization(organization_id)

        if not row.get("logo_ruta"):
            return {"status": "ok", "removed": False}

        try:
            self.repo.set_logo(organization_id, None)
        except Exception:
            logger.exception("No se pudo quitar la referencia del logo de la organizacion %s", organization_id)
            emit_error(route="/organizations/{organization_id}/logo", method="DELETE")

            raise fail(500, "LOGO_REMOVE_FAILED", MSG_REMOVE_FAILED)
        finally:
            self._logos.clear()

        # La referencia ya es NULL: la organizacion vuelve al logo general. Borrar el archivo es limpieza; si falla, el siguiente alta lo barre.
        if row.get("ruta_ftp_base"):
            try:
                self._sweep(self.storage.branding_folder(row["ruta_ftp_base"]), keep=None, organization_id=organization_id)
            except UnsafeFtpValue:
                logger.warning("No se limpio el archivo del logo de la organizacion %s (ruta no valida)", organization_id)

        audit_service.event(actor, AuditAction.ORG_LOGO_REMOVED, organization_id=organization_id)

        return {"status": "ok", "removed": True}

    def _sweep(self, folder, keep: str | None, organization_id: str) -> None:
        try:
            self.storage.delete_logos(folder, keep=keep, service=self.ftp)
        except Exception:
            # Limpieza pendiente: no rompe el logo nuevo ni la organizacion. Los nombres son fijos, asi que el siguiente alta vuelve a barrer.
            logger.warning("Limpieza de logos antiguos pendiente en la organizacion %s", organization_id, exc_info=True)


branding_service = BrandingService()
