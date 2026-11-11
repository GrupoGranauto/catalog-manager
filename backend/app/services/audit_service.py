"""A-16: servicio central de auditoria.

Una sola API para registrar eventos (`audit_service.event`). Se encarga de: actor (solo del usuario ya
validado por el backend, A-02), identificador del evento (UUID v4 del servidor), fecha (CURRENT_TIMESTAMP
de BigQuery, UTC), `request_id` (el de A-10, por contextvar), normalizacion de la accion y el resultado,
sanitizacion y limite de tamano del detalle, y el INSERT.

Modelo (tabla `catalog_manager.auditoria`; las columnas viejas se conservan, las nuevas son opcionales):

    auditoria_id    = event_id (UUID del servidor)         fecha_evento = timestamp UTC del servidor
    usuario_id      = actor (usuario interno validado)     accion       = AuditAction
    resultado       = Outcome (SUCCESS / REJECTED / FAILURE)  codigo_estado = HTTP
    request_id      = X-Request-ID de la peticion
    organizacion_id / catalogo_id / registro_id / campo    = recurso afectado
    tipo_recurso + recurso_id = recurso que no es un registro (rol, usuario)
    metadata        = JSON con datos seguros (conteos, campos cambiados, modo...)
    valor_anterior / valor_nuevo = resumen corto y sanitizado (opcional; nunca el contenido de una fila)

Si el INSERT falla, la operacion de negocio CONTINUA (fail-open) y el error queda en el log del servidor
(nivel ERROR, con traceback y request_id). Nunca se intenta auditar el fallo de la auditoria (sin
recursion). Riesgo residual y endurecimiento: A-32 (ver docs/auditoria.md).
"""

import json
import logging
import re
import uuid
from enum import Enum

from google.cloud import bigquery

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.utils.audit_archive import emit_archive
from app.utils.error_handling import current_request_id
from app.utils.ops_events import OpsEvent, Severity, current_exception_name, emit

logger = logging.getLogger(__name__)


class AuditAction(str, Enum):
    # Usuarios y permisos
    ASSIGN_ROLE = "ASSIGN_ROLE"
    REVOKE_ROLE = "REVOKE_ROLE"
    # Administracion global de accesos (/access): roles por organizacion y catalogos asignados.
    USER_CREATED = "USER_CREATED"
    ORG_ROLE_GRANTED = "ORG_ROLE_GRANTED"
    ORG_ROLE_CHANGED = "ORG_ROLE_CHANGED"
    ORG_ROLE_REVOKED = "ORG_ROLE_REVOKED"
    CATALOG_ACCESS_GRANTED = "CATALOG_ACCESS_GRANTED"
    CATALOG_ACCESS_REVOKED = "CATALOG_ACCESS_REVOKED"
    # Dominios de correo por organizacion (elegibilidad de login; un dominio nunca concede acceso).
    ORG_DOMAIN_CREATED = "ORG_DOMAIN_CREATED"
    ORG_DOMAIN_UPDATED = "ORG_DOMAIN_UPDATED"
    ORG_DOMAIN_DISABLED = "ORG_DOMAIN_DISABLED"
    ORG_DOMAIN_ENABLED = "ORG_DOMAIN_ENABLED"
    ORG_DOMAIN_PRIMARY_CHANGED = "ORG_DOMAIN_PRIMARY_CHANGED"
    # Logo de la organizacion (sin rutas FTP ni bytes en la auditoria).
    ORG_LOGO_CHANGED = "ORG_LOGO_CHANGED"
    ORG_LOGO_REMOVED = "ORG_LOGO_REMOVED"
    # Organizaciones y catalogos
    CREATE_ORGANIZATION = "CREATE_ORGANIZATION"
    UPDATE_ORGANIZATION = "UPDATE_ORGANIZATION"
    CREATE_CATALOG = "CREATE_CATALOG"
    DEACTIVATE_CATALOG = "DEACTIVATE_CATALOG"
    REACTIVATE_CATALOG = "REACTIVATE_CATALOG"
    REQUEST_DELETE_CATALOG = "REQUEST_DELETE_CATALOG"
    APPROVE_DELETE_CATALOG = "APPROVE_DELETE_CATALOG"
    REJECT_DELETE_CATALOG = "REJECT_DELETE_CATALOG"
    # A-28: avance de la eliminacion definitiva. APPROVE_DELETE_CATALOG sigue siendo el evento de FINALIZACION exitosa.
    DELETE_CATALOG_STARTED = "DELETE_CATALOG_STARTED"
    DELETE_CATALOG_TABLE_DELETED = "DELETE_CATALOG_TABLE_DELETED"
    DELETE_CATALOG_FAILED = "DELETE_CATALOG_FAILED"
    # A-28: las imagenes de un registro eliminado van a una papelera (recuperable); nunca se borran de inmediato.
    IMAGE_TRASHED = "IMAGE_TRASHED"
    IMAGE_TRASH_PENDING = "IMAGE_TRASH_PENDING"
    CREATE_OR_UPDATE_TABLE = "CREATE_OR_UPDATE_TABLE"
    # Cancelar cambios pendientes de la tabla fisica: un borrador de catalogo (sin tabla) o solo los campos aun sin columna fisica.
    CANCEL_CATALOG_CREATION = "CANCEL_CATALOG_CREATION"
    CANCEL_PENDING_FIELDS = "CANCEL_PENDING_FIELDS"
    CREATE_FIELD = "CREATE_FIELD"
    UPDATE_FIELD = "UPDATE_FIELD"
    DELETE_FIELD = "DELETE_FIELD"
    # Estructura de campos en bloque: un evento por lote creado y uno por reordenamiento (docs/catalog-field-batch-and-reorder.md).
    CREATE_CATALOG_FIELDS_BATCH = "CREATE_CATALOG_FIELDS_BATCH"
    REORDER_CATALOG_FIELDS = "REORDER_CATALOG_FIELDS"
    # Registros
    CREATE_RECORD = "CREATE_RECORD"
    UPDATE_RECORD = "UPDATE_RECORD"
    DELETE_RECORD = "DELETE_RECORD"
    # Historial por vigencia (H-B): una constancia por operacion, sin valores (las versiones ya conservan el valor anterior).
    ENTITY_CREATED = "ENTITY_CREATED"
    VERSION_CREATED = "VERSION_CREATED"
    VERSION_CORRECTED = "VERSION_CORRECTED"
    VERSION_CLOSED = "VERSION_CLOSED"
    ENTITY_REACTIVATED = "ENTITY_REACTIVATED"
    SET_VIGENCIA_CONFIG = "SET_VIGENCIA_CONFIG"
    # Importacion / exportacion / imagenes
    IMPORT_RECORDS = "IMPORT_RECORDS"
    IMPORT_CATALOG_FROM_FILE = "IMPORT_CATALOG_FROM_FILE"
    EXPORT_RECORDS = "EXPORT_RECORDS"
    UPLOAD_IMAGE = "UPLOAD_IMAGE"
    # Rechazos de seguridad
    ACCESS_REJECTED = "ACCESS_REJECTED"      # A-17: usuario autenticado sin permiso sobre una organizacion/catalogo
    QUERY_REJECTED_LIMIT = "QUERY_REJECTED_LIMIT"
    CREATE_TABLE_REJECTED_UNMANAGED = "CREATE_TABLE_REJECTED_UNMANAGED"
    DROP_TABLE_REJECTED_UNMANAGED = "DROP_TABLE_REJECTED_UNMANAGED"


class Outcome(str, Enum):
    SUCCESS = "SUCCESS"      # la operacion termino
    REJECTED = "REJECTED"    # el sistema la rechazo a proposito (permiso, tabla ajena, limite, validacion)
    FAILURE = "FAILURE"      # fallo inesperado (BigQuery, FTP, error interno)


MAX_TEXT = 200
MAX_METADATA_CHARS = 2000
MAX_METADATA_KEYS = 20
MAX_LIST_ITEMS = 50
REDACTED = "[redacted]"

# Claves de metadata que nunca se guardan (aunque alguien las pase por error).
FORBIDDEN_KEY = re.compile(
    r"pass|secret|token|authoriz|api[_-]?key|cookie|credential|bearer|sql|query|stack|trace|body|content|"
    r"contenido|file|archivo|path|ruta|filtros?|search|busqueda|email|correo|nombre|telefono|phone|"
    r"service[_-]?account|private[_-]?key|google[_-]?service|client[_-]?id|auth[_-]?uri|token[_-]?uri",
    re.IGNORECASE,
)

# Valores que parecen secretos, SQL o rutas internas: se reemplazan completos.
SENSITIVE_VALUE = re.compile(
    r"bearer\s+\S+|AIza[0-9A-Za-z_\-]{20,}|eyJ[0-9A-Za-z_\-]{10,}\.[0-9A-Za-z_\-]{10,}|"
    r"\b(select|insert|update|delete|drop|alter|create)\b[\s\S]{0,200}\b(from|into|set|table)\b|"
    r"[A-Za-z]:\\|(?:^|\s)/(?:home|users|etc|var|usr|root|tmp)/|traceback \(most recent|password\s*[=:]|secret|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY|\"private_key\"\s*:",
    re.IGNORECASE,
)


def mask_email(email: str | None) -> str | None:
    """`ab***@dominio` (nunca el correo completo del usuario objetivo)."""

    if not email or "@" not in email:
        return None

    local, _, domain = email.partition("@")

    return f"{local[:2]}***@{domain}"[:MAX_TEXT]


def clean_text(value: object, limit: int = MAX_TEXT) -> str | None:
    """Texto corto y seguro: None se queda None; secretos/SQL/rutas se reemplazan; se trunca."""

    if value is None:
        return None

    text = str(value)

    if SENSITIVE_VALUE.search(text):
        return REDACTED

    return text[:limit]


def _clean_scalar(value: object):
    if value is None or isinstance(value, (bool, int, float)):
        return value

    return clean_text(value)


def clean_metadata(metadata: dict | None) -> str | None:
    """JSON estable y acotado. Solo claves permitidas, valores escalares o listas cortas de escalares;
    lo anidado se descarta. Si aun asi excede el tope, se reduce a un resumen."""

    if not metadata:
        return None

    cleaned: dict = {}

    for key, value in metadata.items():
        key = str(key)[:40]

        # Los booleanos y numeros (conteos, "filtros aplicados: true") no pueden contener datos: se aceptan
        # con cualquier clave; texto y listas solo con claves permitidas.
        is_number = isinstance(value, (bool, int, float))

        if (FORBIDDEN_KEY.search(key) and not is_number) or len(cleaned) >= MAX_METADATA_KEYS:
            continue

        if isinstance(value, (list, tuple, set)):
            cleaned[key] = [_clean_scalar(v) for v in list(value)[:MAX_LIST_ITEMS] if not isinstance(v, (dict, list))]
        elif isinstance(value, dict):
            continue
        else:
            cleaned[key] = _clean_scalar(value)

    if not cleaned:
        return None

    text = json.dumps(cleaned, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)

    if len(text) > MAX_METADATA_CHARS:
        text = json.dumps(
            {"truncated": True, "keys": sorted(cleaned)[:MAX_METADATA_KEYS]},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )

    return text


class AuditService:

    def build_row(
        self,
        actor: dict,
        action: AuditAction | str,
        *,
        outcome: Outcome | str = Outcome.SUCCESS,
        status_code: int | None = None,
        organization_id: str | None = None,
        catalog_id: str | None = None,
        record_id: str | None = None,
        field: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        metadata: dict | None = None,
        before: object = None,
        after: object = None,
    ) -> dict:
        """Fila normalizada y sanitizada. El actor sale SOLO del usuario autenticado (`actor`, el
        dict que devuelve get_current_user); nada que venga del cliente decide quien hizo la accion."""

        request_id = current_request_id()

        return {
            "auditoria_id": str(uuid.uuid4()),
            "usuario_id": str(actor["usuario_id"])[:MAX_TEXT],
            "organizacion_id": clean_text(organization_id),
            "catalogo_id": clean_text(catalog_id),
            "registro_id": clean_text(record_id),
            "accion": AuditAction(action).value,
            "campo": clean_text(field),
            "valor_anterior": clean_text(before),
            "valor_nuevo": clean_text(after),
            "resultado": Outcome(outcome).value,
            "codigo_estado": int(status_code) if status_code is not None else None,
            "request_id": None if request_id == "-" else request_id,
            "tipo_recurso": clean_text(resource_type, 50),
            "recurso_id": clean_text(resource_id),
            "metadata": clean_metadata(metadata),
        }

    def event(self, actor: dict, action: AuditAction | str, **details) -> bool:
        """Registra un evento. Devuelve True si se guardo. Nunca lanza: un fallo de auditoria no rompe
        la operacion (fail-open), se registra en el log y NO se audita a si mismo."""

        try:
            row = self.build_row(actor, action, **details)

            # A-32: la copia append-only sale ANTES y con independencia del INSERT de BigQuery (si este falla, la evidencia ya
            # existe). emit_archive no lanza y no genera otro evento de auditoria.
            emit_archive(row)

            self._write(row)

            return True
        except Exception:
            logger.error(
                "No se pudo registrar el evento de auditoria (accion=%s)",
                getattr(action, "value", action),
                exc_info=True,
            )

            # A-24: A-16 es fail-open, asi que este fallo debe ser visible de inmediato (sin el mensaje de la excepcion).
            emit(
                OpsEvent.AUDIT_WRITE_FAILED,
                Severity.CRITICAL,
                error_type=current_exception_name(),
                action=str(getattr(action, "value", action)),
            )

            return False

    def _write(self, row: dict) -> None:
        columns = list(row)
        table = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}.auditoria"
        query = (
            f"INSERT INTO `{table}` ({', '.join(columns)}, fecha_evento) "
            f"VALUES ({', '.join('@' + c for c in columns)}, CURRENT_TIMESTAMP())"
        )
        params = [
            bigquery.ScalarQueryParameter(c, "INT64" if c == "codigo_estado" else "STRING", row[c])
            for c in columns
        ]

        bigquery_service.client.query(query, job_config=bigquery.QueryJobConfig(query_parameters=params)).result()

    def list_events(
        self,
        organization_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        where_clause = ""
        query_parameters = [
            bigquery.ScalarQueryParameter("limit", "INT64", limit),
        ]

        if organization_id:
            where_clause = "WHERE a.organizacion_id = @organizacion_id"
            query_parameters.append(
                bigquery.ScalarQueryParameter(
                    "organizacion_id", "STRING", organization_id
                )
            )

        query = f"""
        SELECT
            a.auditoria_id,
            a.usuario_id,
            u.email AS usuario_email,
            a.organizacion_id,
            a.catalogo_id,
            c.nombre AS catalogo_nombre,
            a.registro_id,
            a.accion,
            a.resultado,
            a.request_id,
            a.campo,
            a.valor_anterior,
            a.valor_nuevo,
            a.fecha_evento
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.auditoria` a
        LEFT JOIN `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.usuarios` u
          ON u.usuario_id = a.usuario_id
        LEFT JOIN `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos` c
          ON c.catalogo_id = a.catalogo_id
        {where_clause}
        ORDER BY a.fecha_evento DESC
        LIMIT @limit
        """

        job_config = bigquery.QueryJobConfig(query_parameters=query_parameters)

        rows = bigquery_service.client.query(
            query, job_config=job_config
        ).result()

        return [dict(row.items()) for row in rows]


audit_service = AuditService()
