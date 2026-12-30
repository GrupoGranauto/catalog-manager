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

import hashlib
import json
import logging
import re
import uuid
from enum import Enum

from google.api_core.exceptions import Conflict, NotFound
from google.cloud import bigquery

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_AUDIT_VERIFY, build_job_config
from app.services.record_idempotency import job_identity, job_outcome, region_mismatch, state_unknown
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
    USER_DEACTIVATED = "USER_DEACTIVATED"
    USER_REACTIVATED = "USER_REACTIVATED"
    USER_DELETION_REQUESTED = "USER_DELETION_REQUESTED"
    USER_DELETION_REJECTED = "USER_DELETION_REJECTED"
    USER_DELETED = "USER_DELETED"
    USER_DELETION_FAILED = "USER_DELETION_FAILED"
    USER_PROFILE_UPDATED = "USER_PROFILE_UPDATED"        # cambio del perfil propio (solo que campos, nunca sus valores)
    JOB_TITLE_SAVED = "JOB_TITLE_SAVED"                  # catalogo global de puestos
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
    RECORD_OPERATION_CLOSED = "RECORD_OPERATION_CLOSED"    # E2: un alta pendiente se cerro sin guardar
    UPDATE_RECORD = "UPDATE_RECORD"
    DELETE_RECORD = "DELETE_RECORD"
    DEACTIVATE_RECORD = "DEACTIVATE_RECORD"          # baja logica (Normal con «conservar bajas»)
    REACTIVATE_RECORD = "REACTIVATE_RECORD"
    # Historial por vigencia (H-B): una constancia por operacion, sin valores (las versiones ya conservan el valor anterior).
    ENTITY_CREATED = "ENTITY_CREATED"
    VERSION_CREATED = "VERSION_CREATED"
    VERSION_CORRECTED = "VERSION_CORRECTED"
    VERSION_CLOSED = "VERSION_CLOSED"
    ENTITY_REACTIVATED = "ENTITY_REACTIVATED"
    SET_VIGENCIA_CONFIG = "SET_VIGENCIA_CONFIG"
    # CAT-LOOKUP (etapa 1): declaracion / retiro de la llave de referencia y ciclo de vida de las tablas de control (§27). Sin valores de registros.
    REFERENCE_KEY_DECLARED = "REFERENCE_KEY_DECLARED"
    REFERENCE_KEY_WITHDRAWN = "REFERENCE_KEY_WITHDRAWN"
    REFERENCE_CONTROL_CREATED = "REFERENCE_CONTROL_CREATED"
    REFERENCE_CONTROL_REPAIRED = "REFERENCE_CONTROL_REPAIRED"
    REFERENCE_CONTROL_DELETED = "REFERENCE_CONTROL_DELETED"
    REFERENCE_CONTROL_MISSING = "REFERENCE_CONTROL_MISSING"
    REFERENCE_PROTECTION_DISABLED = "REFERENCE_PROTECTION_DISABLED"
    RETENTION_ENABLED = "RETENTION_ENABLED"
    # Importacion / exportacion / imagenes
    # CAT-OBJETIVOS: planes de objetivos. Sin valores capturados.
    OBJECTIVE_PLAN_CREATED = "OBJECTIVE_PLAN_CREATED"
    OBJECTIVE_PLAN_CONFIGURED = "OBJECTIVE_PLAN_CONFIGURED"
    OBJECTIVE_PLAN_ACCESS_CHANGED = "OBJECTIVE_PLAN_ACCESS_CHANGED"
    OBJECTIVE_PLAN_DRAFT_SAVED = "OBJECTIVE_PLAN_DRAFT_SAVED"
    OBJECTIVE_PLAN_APPROVED = "OBJECTIVE_PLAN_APPROVED"
    OBJECTIVE_PLAN_PUBLISHED = "OBJECTIVE_PLAN_PUBLISHED"
    OBJECTIVE_PLAN_VOIDED = "OBJECTIVE_PLAN_VOIDED"
    OBJECTIVE_PLAN_PERIOD_REOPENED = "OBJECTIVE_PLAN_PERIOD_REOPENED"
    OBJECTIVE_PLAN_REJECTED = "OBJECTIVE_PLAN_REJECTED"
    IMPORT_RECORDS = "IMPORT_RECORDS"
    IMPORT_CATALOG_FROM_FILE = "IMPORT_CATALOG_FROM_FILE"
    EXPORT_RECORDS = "EXPORT_RECORDS"
    SAVE_CATALOG_FILTER = "SAVE_CATALOG_FILTER"          # predeterminado de filtros de un catalogo (los personales son preferencias y no se auditan)
    DELETE_CATALOG_FILTER = "DELETE_CATALOG_FILTER"      # quita ese predeterminado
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


# E2: eventos de AuditService.event_once (como mucho uno por operacion y accion).
ONCE_JOB_PREFIX = "cm_aud_v1"
ONCE_MAX_ATTEMPTS = 20                    # como mucho UN job nuevo por llamada; el margen cubre caidas repetidas de la auditoria sin dejar un hueco definitivo
ONCE_WAIT_SECONDS = 10.0
_ONCE_NAMESPACE = uuid.UUID("0b7a3d52-9c1e-5f46-8a2b-6d4e1f905c37")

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


_control_locations: dict[str, str] = {}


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

    def keyed_dedupe(self, catalog_id: str, registro_id: str) -> str:
        """Identidad de un evento de un registro creado con clave. Sale de datos que conserva la FILA, para que el alta, el cierre, el borrado y la conciliacion compitan por el mismo job_id."""

        return f"{self._audit_table()}|{catalog_id}|{registro_id}"

    @staticmethod
    def _once_digest(dedupe: str, action: str) -> str:
        return hashlib.sha256(f"{dedupe}:{action}".encode("utf-8")).hexdigest()

    def once_event_id(self, dedupe: str, action: AuditAction | str) -> str:
        return str(uuid.uuid5(_ONCE_NAMESPACE, self._once_digest(dedupe, AuditAction(action).value)))

    @staticmethod
    def _audit_table() -> str:
        return f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}.auditoria"

    def event_once(self, dedupe: str, actor: dict, action: AuditAction | str, **details) -> bool:
        """Como `event`, pero COMO MUCHO UNA fila por (`dedupe`, accion), aunque varias peticiones lo registren a la vez o se repita despues. Sin columnas nuevas: el INSERT es un job con
        `job_id` determinista, que BigQuery solo acepta una vez; solo se usa otro id si el anterior fallo confirmado sin escribir. True = el evento esta guardado o lo esta escribiendo otra
        peticion. Nunca lanza (fail-open, como `event`)."""

        try:
            row = self.build_row(actor, action, **details)
            digest = self._once_digest(dedupe, row["accion"])
            row["auditoria_id"] = str(uuid.uuid5(_ONCE_NAMESPACE, digest))

            return self._write_once(row, digest)
        except Exception:
            logger.error("No se pudo registrar el evento de auditoria (accion=%s)", getattr(action, "value", action), exc_info=True)
            emit(OpsEvent.AUDIT_WRITE_FAILED, Severity.CRITICAL, error_type=current_exception_name(), action=str(getattr(action, "value", action)))

            return False

    def _control_location(self) -> str:
        """Region del dataset de control: la del job de auditoria (fija; un dataset no cambia de region)."""

        reference = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        location = _control_locations.get(reference)

        if location is None:
            location = str(bigquery_service.client.get_dataset(reference).location or "").strip().upper()

            if not location:
                raise RuntimeError("El dataset de control no informa su region")

            _control_locations[reference] = location

        return location

    def require_control_location(self, expected: str) -> None:
        """El sello es un INSERT en la auditoria dentro de la region de los jobs del alta: en otra region no podria escribirse. Falla cerrado, sin escribir."""

        try:
            actual = self._control_location()
        except Exception as error:  # noqa: BLE001
            logger.error("idempotency_control_location_unavailable error=%s", type(error).__name__)
            raise state_unknown() from None

        if actual != expected:
            logger.error("idempotency_control_region_mismatch")
            raise region_mismatch()

    def event_present(self, auditoria_id: str) -> bool:
        """Evidencia positiva: la fila del evento esta en la tabla. Cualquier error se propaga (quien llama falla cerrado)."""

        config = build_job_config(OP_AUDIT_VERIFY, query_parameters=[bigquery.ScalarQueryParameter("auditoria_id", "STRING", auditoria_id)])
        rows = bigquery_service.client.query(f"SELECT COUNT(*) AS total FROM `{self._audit_table()}` WHERE auditoria_id = @auditoria_id", job_config=config).result()

        return int(next(iter(rows))["total"]) > 0

    def created_records(self, registro_ids: list[str]) -> set[tuple[str, str]]:
        """(catalogo_id, registro_id) de los CREATE_RECORD exitosos que ya constan para esos registros."""

        if not registro_ids:
            return set()

        config = build_job_config(OP_AUDIT_VERIFY, query_parameters=[
            bigquery.ArrayQueryParameter("registro_ids", "STRING", list(registro_ids)),
            bigquery.ScalarQueryParameter("accion", "STRING", AuditAction.CREATE_RECORD.value),
            bigquery.ScalarQueryParameter("resultado", "STRING", Outcome.SUCCESS.value),
        ])
        rows = bigquery_service.client.query(
            f"SELECT catalogo_id, registro_id FROM `{self._audit_table()}` WHERE accion = @accion AND resultado = @resultado AND registro_id IN UNNEST(@registro_ids)", job_config=config,
        ).result()

        return {(str(row["catalogo_id"]), str(row["registro_id"])) for row in rows}

    def seal_row(self, actor: dict, auditoria_id: str, **details) -> dict:
        """Fila del evento que escribe el SELLO de cierre (el INSERT del sello ES la auditoria del cierre)."""

        row = self.build_row(actor, AuditAction.RECORD_OPERATION_CLOSED, metadata={"idempotent_via": "seal"}, **details)
        row["auditoria_id"] = auditoria_id

        return row

    def _is_own_event_job(self, job, row: dict) -> bool:
        """El job que ocupa un id determinista es de verdad el INSERT de ESTE evento (y, con identidad configurada, de esa identidad)."""

        try:
            params = {parameter.name: parameter.value for parameter in job.query_parameters}
            identity = job_identity()

            return (
                job.job_type == "query"
                and str(job.query).lstrip().startswith(f"INSERT INTO `{self._audit_table()}`")
                and params.get("auditoria_id") == row["auditoria_id"]
                and (not identity or str(job.user_email or "").lower() == identity)
            )
        except Exception:  # noqa: BLE001 - un job ilegible no es evidencia
            return False

    def _write_once(self, row: dict, digest: str) -> bool:
        location = self._control_location()
        project = settings.google_cloud_project

        def existing(job_id):
            try:
                return bigquery_service.client.get_job(job_id, project=project, location=location)
            except NotFound:
                return None

        for attempt in range(1, ONCE_MAX_ATTEMPTS + 1):
            job_id = f"{ONCE_JOB_PREFIX}_{digest[:40]}_a{attempt}"

            try:
                job = self._write(row, job_id=job_id, location=location, project=project, job_retry=None)
            except Conflict:                        # otra peticion ya tiene este id: no se escribe otra vez
                other = existing(job_id)
                state = job_outcome(other)

                if state == "failed":
                    continue

                if state in ("running", "succeeded"):
                    if not self._is_own_event_job(other, row):
                        raise RuntimeError("El job de auditoria no corresponde a este evento") from None

                    return True

                # Terminado sin confirmacion (cancelado, error interno...): un job DONE ya no puede escribir, asi que decide la FILA.
                if other is None or getattr(other, "state", None) != "DONE" or not self._is_own_event_job(other, row):
                    raise RuntimeError("Auditoria unica en estado desconocido") from None

                if self.event_present(row["auditoria_id"]):
                    return True

                continue
            except Exception:
                emit_archive(row)                   # A-32: la copia independiente sale aunque el INSERT no se confirme

                if job_outcome(existing(job_id)) == "succeeded":
                    return True

                raise

            emit_archive(row)                       # solo quien crea el job: sin copias repetidas
            job.result(timeout=ONCE_WAIT_SECONDS, job_retry=None)

            return True

        raise RuntimeError("Auditoria unica sin intentos disponibles")

    def insert_parts(self, row: dict) -> dict:
        """Las piezas del INSERT del evento, para escribirlo dentro de la transaccion de otra operacion (image_journal une las de varias en una sentencia)."""

        return {
            "table": self._audit_table(),
            "columns": [*row, "fecha_evento"],
            "values": [*(f"@{column}" for column in row), "CURRENT_TIMESTAMP()"],
            "params": [bigquery.ScalarQueryParameter(c, "INT64" if c == "codigo_estado" else "STRING", row[c]) for c in row],
        }

    def insert_statement(self, row: dict) -> tuple[str, list]:
        parts = self.insert_parts(row)

        return f"INSERT INTO `{parts['table']}` ({', '.join(parts['columns'])}) VALUES ({', '.join(parts['values'])})", parts["params"]

    def _write(self, row: dict, **job_options):
        query, params = self.insert_statement(row)

        job = bigquery_service.client.query(query, job_config=bigquery.QueryJobConfig(query_parameters=params), **job_options)

        if not job_options:
            job.result()

        return job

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
