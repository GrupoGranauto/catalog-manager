"""A-24: eventos operativos ALERTABLES, con campos estables y sin datos sensibles.

Un evento operativo es una linea JSON en el logger `app.ops` (Cloud Run la recoge como `jsonPayload` y la
severidad se mapea sola). Las metricas basadas en logs y las politicas de alerta de Cloud Monitoring se definen sobre
estos campos (ver docs/monitoreo-alertas.md y scripts/configure_monitoring_alerts.py). Un evento registrado NO
es una alerta: la mayoria (401, 403, 429 sueltos) solo se agrega y se alerta ante un pico.

Reglas de privacidad (se aplican aqui, no en quien llama):
- solo se aceptan los campos de `FIELDS`, cada uno con su validador; cualquier otro campo se DESCARTA;
- un valor que no cumple su formato se descarta (no se "limpia"): nunca texto libre, SQL, correos, tokens ni mensajes
  de excepcion; de un error solo se guarda el NOMBRE de la clase;
- `request_id` (el de A-10) viaja en el log para investigar, pero no se usa como etiqueta de ninguna metrica.

`emit` nunca lanza: observabilidad no debe romper una peticion.
"""

import json
import logging
import os
import re
import sys
import traceback
from enum import Enum

OPS_LOGGER_NAME = "app.ops"
logger = logging.getLogger(OPS_LOGGER_NAME)
logger.propagate = False                 # no duplicar la linea en el formato de texto del logger `app`


class OpsEvent(str, Enum):
    UNHANDLED_ERROR = "UNHANDLED_ERROR"          # error no controlado (A-10) distinto de BigQuery / FTP
    AUDIT_WRITE_FAILED = "AUDIT_WRITE_FAILED"    # A-16 es fail-open: la operacion siguio sin su evento de auditoria
    BIGQUERY_FAILURE = "BIGQUERY_FAILURE"        # fallo inesperado de BigQuery (no el rechazo por presupuesto de A-09)
    FTP_FAILURE = "FTP_FAILURE"                  # fallo de conexion / login / subida / borrado de FTPS
    ACCESS_REJECTED = "ACCESS_REJECTED"          # A-17: 403 de un usuario autenticado (acotado como la auditoria)
    RATE_LIMITED = "RATE_LIMITED"                # A-15: un cubo nuevo agoto su limite (acotado, uno por rechazo nuevo)
    STARTUP_REJECTED = "STARTUP_REJECTED"        # A-21: la configuracion no es valida y el servicio no arranca
    BACKUP_FAILED = "BACKUP_FAILED"              # RESERVADO (A-20): aun no hay job programado que lo emita
    BACKUP_MISSING = "BACKUP_MISSING"            # RESERVADO (A-20)
    VALIDATION_REJECTED = "VALIDATION_REJECTED"  # DASH-02: 400 agregados por ventana (no es una alerta)


class Severity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


SEVERITY_LEVEL = {
    Severity.INFO: logging.INFO,
    Severity.WARNING: logging.WARNING,
    Severity.ERROR: logging.ERROR,
    Severity.CRITICAL: logging.CRITICAL,
}

ENVIRONMENTS = {"development", "test", "production"}
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_ROUTE = re.compile(r"/[A-Za-z0-9_\-./{}]{0,119}")
_IDENT = re.compile(r"[A-Za-z0-9_.]{1,80}")
_UPPER = re.compile(r"[A-Z][A-Z0-9_]{0,59}")
_LOWER = re.compile(r"[a-z][a-z0-9_]{0,39}")
_METHOD = re.compile(r"[A-Z]{3,7}")

# campo -> validador (devuelve el valor normalizado o None si no es valido)
FIELDS = {
    "request_id": lambda v: v if isinstance(v, str) and _UUID.fullmatch(v) else None,
    "route": lambda v: v if isinstance(v, str) and _ROUTE.fullmatch(v) else None,           # PLANTILLA de ruta, nunca la URL
    "method": lambda v: v if isinstance(v, str) and _METHOD.fullmatch(v) else None,
    "status_code": lambda v: v if isinstance(v, int) and not isinstance(v, bool) and 100 <= v <= 599 else None,
    "duration_ms": lambda v: v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 3_600_000 else None,
    "resource_type": lambda v: v if isinstance(v, str) and _LOWER.fullmatch(v) else None,
    "error_type": lambda v: v if isinstance(v, str) and _IDENT.fullmatch(v) else None,     # nombre de la clase
    "category": lambda v: v if isinstance(v, str) and _UPPER.fullmatch(v) else None,       # categoria de rate limit
    "permission": lambda v: v if isinstance(v, str) and _UPPER.fullmatch(v) else None,     # permiso A-17
    "action": lambda v: v if isinstance(v, str) and _UPPER.fullmatch(v) else None,         # accion de auditoria
}


def resource_id(value) -> str | None:
    """Id de recurso apto para el log: solo un UUID, en minusculas. Llega de la URL, a veces sin autenticar."""

    text = value.lower() if isinstance(value, str) else ""

    return text if _UUID.fullmatch(text) else None


# Campos que SOLO admite un evento concreto. DASH-02 (agregado de 400) lleva ids de recurso por decision del Owner (16-12);
# los demas eventos siguen descartandolos.
_VALIDATION_FIELDS = {
    "error_code": lambda v: v if isinstance(v, str) and _UPPER.fullmatch(v) else None,
    "catalog_id": resource_id,
    "organization_id": resource_id,
    "count": lambda v: v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else None,
    "window_seconds": lambda v: v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None,
}

EVENT_FIELDS = {OpsEvent.VALIDATION_REJECTED: _VALIDATION_FIELDS}


def _environment() -> str:
    try:
        from app.config import settings

        return str(getattr(settings.environment, "value", settings.environment)).lower()
    except Exception:
        return "unknown"


def build_event(event: OpsEvent, severity: Severity, environment: str | None = None, **fields) -> dict:
    """Diccionario ya validado: solo campos permitidos y con formato valido."""

    record = {
        "severity": Severity(severity).value,
        "message": OpsEvent(event).value,
        "event": OpsEvent(event).value,
        "environment": environment if environment in ENVIRONMENTS else _environment(),
    }

    if "request_id" not in fields:
        try:
            from app.utils.error_handling import current_request_id

            fields["request_id"] = current_request_id()
        except Exception:
            pass

    for name, value in fields.items():
        validator = FIELDS.get(name) or EVENT_FIELDS.get(OpsEvent(event), {}).get(name)

        if validator is None or value is None:
            continue

        clean = validator(value)

        if clean is not None:
            record[name] = clean

    return record


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(record.ops, ensure_ascii=False, sort_keys=True)


def configure_ops_logging() -> None:
    """Handler JSON por stderr (Cloud Run). En `test` no escribe en pantalla (las pruebas lo capturan con assertLogs)."""

    if any(getattr(h, "_a24", False) for h in logger.handlers):
        return

    handler = logging.NullHandler() if _environment() == "test" else logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler._a24 = True
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def emit(event: OpsEvent, severity: Severity = Severity.ERROR, *, environment: str | None = None, **fields) -> None:
    try:
        configure_ops_logging()
        record = build_event(event, severity, environment, **fields)
        logger.log(SEVERITY_LEVEL[Severity(severity)], record["message"], extra={"ops": record})
    except Exception:
        pass


def classify_error(error: BaseException) -> tuple[OpsEvent, str | None]:
    """(evento, resource_type) segun DONDE fallo, mirando el traceback (no el mensaje):
    BigQuery si falla en una excepcion de google.* o en bigquery_service / bq_policy; FTP si pasa por ftp_service."""

    files = []

    try:
        files = [frame.filename.replace("\\", "/") for frame in traceback.extract_tb(error.__traceback__)]
    except Exception:
        pass

    module = type(error).__module__ or ""

    if any(name.endswith("/ftp_service.py") for name in files) or module.startswith(("ftplib", "ssl")):
        return OpsEvent.FTP_FAILURE, "ftp"
    if module.startswith(("google.", "grpc")) or any(name.endswith(("/bigquery_service.py", "/bq_policy.py")) for name in files):
        return OpsEvent.BIGQUERY_FAILURE, "bigquery"

    return OpsEvent.UNHANDLED_ERROR, None


def current_exception_name() -> str | None:
    """Nombre de la clase de la excepcion que se esta manejando (dentro de un `except`)."""

    error = sys.exc_info()[1]

    return type(error).__name__ if error is not None else None


def emit_error(error: BaseException | None = None, **fields) -> None:
    """Evento del tipo que corresponda al error (solo el NOMBRE de la clase, nunca su mensaje).
    Sin argumento usa la excepcion que se esta manejando (dentro de un `except`)."""

    error = error or sys.exc_info()[1]

    if error is None:
        return

    event, resource = classify_error(error)
    fields.setdefault("resource_type", resource)
    emit(event, Severity.ERROR, error_type=type(error).__name__, **fields)


def report_startup_rejected(error: BaseException | None = None) -> None:
    """La configuracion no es valida (A-21). Se llama antes de relanzar el error: aun no existe `settings`."""

    error = error or sys.exc_info()[1] or Exception()
    declared = os.environ.get("ENVIRONMENT", "development").strip().lower()
    emit(OpsEvent.STARTUP_REJECTED, Severity.CRITICAL, environment=declared if declared in ENVIRONMENTS else "unknown",
         error_type=type(error).__name__)
