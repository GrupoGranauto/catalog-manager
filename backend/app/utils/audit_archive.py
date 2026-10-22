"""A-32: copia append-only de los eventos de auditoria (segunda evidencia, independiente de BigQuery).

`catalog_manager.auditoria` (A-16) es una tabla del mismo dataset donde la cuenta de runtime tiene permiso de escritura: un bug o una
identidad comprometida podria modificarla o borrarla. Cada evento de A-16 se emite ADEMAS como una linea JSON estructurada en el
logger `app.audit` (stderr de Cloud Run -> Cloud Logging, ingerido por la plataforma, sin credenciales de escritura en la app). Un sink
con filtro exacto (ver `SINK_FILTER` y scripts/configure_audit_archive.py) la enruta a un bucket de Logging dedicado, fuera del alcance
de la cuenta de runtime. Este modulo solo EMITE; el destino se configura aparte (docs/auditoria-append-only.md).

Reglas:
- El mismo `event_id` (= `auditoria_id`) y el mismo `request_id` que la fila de BigQuery: permiten emparejar ambas evidencias.
- Solo se archivan los campos de `ARCHIVED_FIELDS`. NUNCA `valor_anterior` / `valor_nuevo` (resumenes de valores de negocio): solo
  quedan cubiertos por `audit_record_hash`, que permite detectar que la fila mutable fue alterada sin copiar su contenido.
- `audit_record_hash` = SHA-256 de la fila ya sanitizada de A-16 (JSON canonico, sin secretos ni HMAC): sirve para comparar la fila
  de BigQuery contra el archivo; no es una cadena criptografica ni una prueba de autoria.
- La emision es independiente del INSERT de BigQuery (se hace antes): si el INSERT falla, la evidencia append-only del evento ya salio.
- `emit_archive` nunca lanza y nunca genera otro evento de auditoria (sin recursion); un fallo solo se registra en el log del servidor.
- Un reintento o re-emision del mismo evento repite el `event_id`: es el mismo evento logico (no se deduplica en el destino).
"""

import datetime
import hashlib
import json
import logging
import re
import sys

ARCHIVE_LOGGER_NAME = "app.audit"
APPLICATION = "catalog-manager"
SCHEMA_VERSION = 1
HASH_PREFIX = "sha256:v1:"

logger = logging.getLogger(ARCHIVE_LOGGER_NAME)
logger.propagate = False                 # no duplicar la linea en el formato de texto del logger `app`
_failure_logger = logging.getLogger("app.audit_archive_failure")

# fila de A-16 -> nombre en el archivo. Todo lo que no este aqui NO se archiva.
ARCHIVED_FIELDS = {
    "auditoria_id": "event_id",
    "usuario_id": "actor_id",
    "organizacion_id": "organization_id",
    "catalogo_id": "catalog_id",
    "registro_id": "record_id",
    "accion": "action",
    "campo": "field",
    "resultado": "outcome",
    "codigo_estado": "status_code",
    "request_id": "request_id",
    "tipo_recurso": "resource_type",
    "recurso_id": "resource_id",
    "metadata": "metadata",
}
EXCLUDED_FIELDS = ("valor_anterior", "valor_nuevo")

# Filtro EXACTO del sink de produccion. Un campo mas amplio (p. ej. severity) capturaria logs de otros sistemas del proyecto.
SINK_SERVICE = "catalog-manager-api-prod"
SINK_FILTER = (
    'resource.type="cloud_run_revision" '
    f'AND resource.labels.service_name="{SINK_SERVICE}" '
    f'AND jsonPayload.application="{APPLICATION}" '
    "AND jsonPayload.audit_append_only=true "
    'AND jsonPayload.environment="production"'
)


def _environment() -> str:
    try:
        from app.config import settings

        return str(getattr(settings.environment, "value", settings.environment)).lower()
    except Exception:
        return "unknown"


def record_hash(row: dict) -> str:
    """Hash determinista de la fila SANITIZADA de A-16 (las columnas que genera `build_row`). Para comparar la fila de BigQuery
    con el archivo: se recalcula con los mismos 15 campos; si coincide, la fila no fue modificada."""

    canonical = json.dumps(
        {key: row.get(key) for key in sorted(row)}, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )

    return HASH_PREFIX + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.\-]{1,60}")
MAX_METADATA_LIST = 20


def _safe_value(value):
    if isinstance(value, (bool, int, float)) or value is None:
        return value

    if isinstance(value, str) and _SAFE_TOKEN.fullmatch(value):
        return value

    return "[omitido]"


def archive_metadata(metadata: str | None) -> str | None:
    """La metadata de A-16 ya viene sanitizada, pero aqui se reduce otra vez a lo que da evidencia forense sin texto libre: numeros,
    booleanos y fichas cortas (`[A-Za-z0-9_.-]`, p. ej. un rol, un formato, una fase o un nombre de campo). Cualquier otro texto
    (espacios, `@`, `/`, SQL, frases) se reemplaza por `[omitido]`; lo anidado se descarta. Limite: una ficha sin espacios se conserva,
    asi que quien llama a A-16 sigue sin poder poner datos de negocio en la metadata."""

    if not metadata:
        return None

    try:
        data = json.loads(metadata)
    except ValueError:
        return None

    if not isinstance(data, dict):
        return None

    safe = {}

    for key, value in data.items():
        if isinstance(value, list):
            safe[str(key)[:40]] = [_safe_value(v) for v in value[:MAX_METADATA_LIST] if not isinstance(v, (dict, list))]
        elif not isinstance(value, dict):
            safe[str(key)[:40]] = _safe_value(value)

    return json.dumps(safe, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if safe else None


def build_archive_record(row: dict, environment: str | None = None, now: datetime.datetime | None = None, synthetic: bool = False) -> dict:
    moment = now or datetime.datetime.now(datetime.timezone.utc)

    record = {
        "severity": "NOTICE",
        "message": "AUDIT_EVENT",
        "application": APPLICATION,
        "audit_append_only": True,
        "schema_version": SCHEMA_VERSION,
        "environment": environment or _environment(),
        "event_time_utc": moment.astimezone(datetime.timezone.utc).isoformat(),
    }

    for source, target in ARCHIVED_FIELDS.items():
        value = row.get(source)

        if source == "metadata":
            value = archive_metadata(value)

        if value is not None:
            record[target] = value

    record["has_before_after"] = row.get("valor_anterior") is not None or row.get("valor_nuevo") is not None
    record["audit_record_hash"] = record_hash(row)

    if synthetic:
        record["synthetic"] = True

    return record


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(record.audit_archive, ensure_ascii=False, sort_keys=True)


def configure_archive_logging() -> None:
    """Handler JSON por stderr (Cloud Run). En `test` no escribe en pantalla (las pruebas lo capturan)."""

    if any(getattr(h, "_a32", False) for h in logger.handlers):
        return

    handler = logging.NullHandler() if _environment() == "test" else logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter())
    handler._a32 = True
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def emit_archive(row: dict, *, environment: str | None = None, synthetic: bool = False) -> bool:
    """Emite la copia append-only. True si se emitio. Nunca lanza y nunca audita su propio fallo."""

    try:
        configure_archive_logging()
        record = build_archive_record(row, environment=environment, synthetic=synthetic)
        logger.info(record["message"], extra={"audit_archive": record})

        return True
    except Exception:
        # Solo el tipo de la excepcion: sin valores de la fila ni mensajes que puedan llevar datos.
        try:
            _failure_logger.error("No se pudo emitir la copia append-only de auditoria (%s)", _current_exception_name())
        except Exception:
            pass

        return False


def _current_exception_name() -> str:
    exc_type = sys.exc_info()[0]

    return exc_type.__name__ if exc_type else "desconocido"
