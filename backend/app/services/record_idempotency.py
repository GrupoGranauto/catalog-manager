"""PHASE-4A / E2: idempotencia del ALTA NORMAL de registros con un `job_id` determinista de BigQuery. Sin tablas ni columnas nuevas.

APAGADO por defecto. Interruptor IDEMPOTENT_CREATE=off|drain|on (se lee al arrancar). Un valor no reconocido equivale a `off`. En CUALQUIER modo una clave de este formato nunca se escribe sin el
protocolo:
  * off sin IDEMPOTENT_CREATE_IDENTITY: la clave se rechaza (503 IDEMPOTENCY_DRAINING) sin tocar BigQuery y las rutas de recuperacion no existen. El alta sin clave es la de siempre;
  * off con identidad, o drain: NO nace ningun job escritor; solo se responde lo que ya existe, se consulta y se cierra. No se anuncia. El alta sin clave es la de siempre;
  * on: alta idempotente anunciada; un alta normal SIN clave se rechaza (428). Exige AUDIT_RECONCILE=hourly.
Una imagen anterior a esta ignora la cabecera: bajar a ella pierde la garantia y esperar (48 h) solo reduce operaciones en vuelo.

Garantia: una clave valida produce como maximo UN registro. NO impide capturar lo mismo con OTRA clave.

Como funciona: `job_id` = cm_ins_v1_{hash del ambito}_a{n}. BigQuery rechaza crear (jobs.insert) un job con un id ya usado, asi que de N envios de una clave solo uno crea cada job. El alcance de
esa unicidad no esta documentado: proyecto de jobs, region E IDENTIDAD son fijos (IDEMPOTENT_CREATE_LOCATION, IDEMPOTENT_CREATE_IDENTITY) y se comprueban en cada job leido. Reglas que NO se relajan:
  * la clave queda ATADA al contenido de su primer job: otro contenido es 422 en cualquier estado (exito, en curso, fallo confirmado, cancelado o ambiguo). Sin ningun job (rechazo de validacion o corte
    antes de crearlo) no hay vinculo, y el primer job que BigQuery acepte lo fija;
  * solo se crea el intento n+1 cuando el job n esta DONE con un error de una razon CONFIRMADA como "sin escritura" (`NO_WRITE_REASONS`) y sin filas afectadas;
  * si el estado no se puede confirmar (job ilegible, ajeno, inexistente tras un error, razon no confirmada, exito sin exactamente 1 fila) se responde 503 y NUNCA se crea otro job escritor;
  * en la peticion que ve fallar SU propio job no se reintenta: el siguiente intento lo pide el cliente con la misma clave;
  * `job_retry=None` siempre: la libreria no debe reejecutar un job con id propio.

CIERRE (`close`): inserta un job SELLO con el MISMO `job_id` que usaria el siguiente escritor. Para cada id gana el escritor o el sello, nunca ambos. El sello es el propio INSERT del evento de
auditoria RECORD_OPERATION_CLOSED: cierre y evidencia son un solo job. Solo CIERRA un sello con exito confirmado; uno en curso es `in_progress` y uno fallido solo consume su id (no cierra ni permite
otra clave). Un sello se reconoce antes de comparar la huella. Solo responde `closed` si ningun escritor de la clave confirmo ni podra confirmar; ante cualquier duda, 503. Nunca cancela un job ni salta
uno en curso.

Vigencias: para ESCRIBIR, 24 h (se vuelve a comprobar antes de cada envio). Para CONSULTAR y CERRAR, 150 dias (dentro de los seis meses de historial de jobs); fuera, la ausencia de job no prueba nada.

La huella del contenido va en una etiqueta del job: sha256(clave + cuerpo canonico). Nunca se registra en logs la clave, la huella ni valores.
"""

import hashlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from google.api_core.exceptions import Conflict, NotFound
from google.cloud import bigquery

from app.config import settings
from app.services import reference_control as rc
from app.services import reference_guard
from app.services import reference_keys as rk
from app.services.bigquery_service import bigquery_service
from app.services.reference_guard import TXN_LABEL
from app.services.bq_policy import (
    OP_RECORD_INSERT,
    OP_RECORD_SEAL,
    OP_RECORD_VERIFY,
    QueryBudgetExceeded,
    build_job_config,
    safe_label_value,
)

logger = logging.getLogger("app.idempotency")

HEADER = "Idempotency-Key"
MODES = ("off", "drain", "on")

TTL_MS = 24 * 60 * 60 * 1000
MAX_SKEW_MS = 10 * 60 * 1000
# Horizonte de recuperacion: menor que los seis meses de historial de jobs.
HORIZON_MS = 150 * 24 * 60 * 60 * 1000
MAX_ATTEMPTS = 5
RUNNING_WAIT_SECONDS = 10.0
RETRY_AFTER_SECONDS = 3
NOT_FOUND_RETRIES = 3

JOB_PREFIX = "cm_ins_v1"
FINGERPRINT_LABEL = "cm_fp"
LABEL_HEX_LENGTH = 60                      # una etiqueta de BigQuery admite 63 caracteres
_REGISTRO_NAMESPACE = uuid.UUID("6f1c2a0e-5b7d-5c39-9a4e-2d8f1b6c7e90")

# Razones de un job DONE con error que garantizan que la sentencia NO escribio (rechazo de la propia sentencia o de sus limites). E0 midio errores de ejecucion, bytesBilledLimitExceeded y columna
# inexistente. `stopped` (cancelado), errores internos o del backend y razones desconocidas quedan FUERA a proposito: no se avanza de intento hasta verificarlos.
NO_WRITE_REASONS = frozenset({
    "invalid", "invalidQuery", "bytesBilledLimitExceeded", "billingTierLimitExceeded", "resourcesExceeded",
    "accessDenied", "notFound", "quotaExceeded", "rateLimitExceeded",
})

# --- Marcador de las filas creadas con clave ---
_KEYED_TAG = b"cm-keyed-v1"               # los 4 ultimos bytes del registro_id dependen del catalogo y de los otros 12: la version 5 sola no prueba el origen

# --- Sello ---
SEAL_LABEL = "cm_seal"
SEAL_FINGERPRINT = "sealed"               # nunca coincide con una huella de contenido (60 hexadecimales): el codigo anterior lo trata como otro contenido y no avanza
_SEAL_EVENT_NAMESPACE = uuid.UUID("3d9b1f74-2a6c-5e18-b4d0-7c5a9e2f1b83")
SEAL_MAX_BYTES = 10 * 1024 * 1024
IDENTITY_SQL = "SELECT SESSION_USER() AS who"
IDENTITY_MISMATCH_SECONDS = 60.0           # una identidad erronea no repite la consulta en cada peticion
_FINGERPRINT_PATTERN = re.compile(r"[0-9a-f]{60}")
_TABLE_PATH = re.compile(r"[A-Za-z0-9_\-]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+")
_INSERT_TARGET = re.compile(r"\s*INSERT\s+INTO\s+`([A-Za-z0-9_\-]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+)`", re.IGNORECASE)

_KEY_PATTERN = re.compile(r"(\d{13})\.[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")

# Reloj y espera sustituibles en pruebas.
_now = time.time
_monotonic = time.monotonic
_sleep = time.sleep

_warned = {"invalid_mode": False}
_verified_identity: set[str] = set()
_mismatched_identity: dict[str, float] = {}

MSG_KEY_INVALID = "La clave de idempotencia no es valida."
MSG_KEY_EXPIRED = "La clave de idempotencia esta fuera de su vigencia. Revisa la lista antes de capturar de nuevo."
MSG_KEY_REUSED = "Esta clave ya se uso con otro contenido. No se guardo nada nuevo."
MSG_STATE_UNKNOWN = "No pudimos confirmar si el registro se guardo. Reintenta con la misma clave."
MSG_WRITE_FAILED = "El registro no se guardo. Puedes reintentar con la misma clave."
MSG_EXHAUSTED = "El registro no se guardo tras varios intentos."
MSG_REGION = "La configuracion de region del catalogo no permite garantizar un alta sin duplicados."
MSG_CLOSED = "Ese envio se cerro sin guardar el registro."
MSG_UNVERIFIABLE = "Esta clave es demasiado antigua para comprobar su resultado. Revisa la lista."
MSG_DRAINING = "El alta con proteccion contra duplicados se esta desactivando. No se creo ningun envio nuevo."
MSG_IDENTITY = "La configuracion de identidad no permite garantizar un alta sin duplicados."
MSG_KEY_REQUIRED = "No se guardo el registro. Recarga la pagina antes de volver a guardar."


class IdempotencyRejection(HTTPException):
    """Rechazo con codigo estable. `retryable` = se puede repetir CON LA MISMA CLAVE."""

    def __init__(self, status_code: int, code: str, message: str, retryable: bool = False, **extra):
        headers = {"Retry-After": str(RETRY_AFTER_SECONDS)} if retryable else None
        super().__init__(status_code=status_code, detail={"code": code, "message": message, "retryable": retryable, **extra}, headers=headers)
        self.code = code
        self.retryable = retryable


def state_unknown() -> IdempotencyRejection:
    return IdempotencyRejection(503, "IDEMPOTENCY_STATE_UNKNOWN", MSG_STATE_UNKNOWN, retryable=True)


def _reused() -> IdempotencyRejection:
    return IdempotencyRejection(422, "IDEMPOTENCY_KEY_REUSED", MSG_KEY_REUSED)


def _write_failed() -> IdempotencyRejection:
    return IdempotencyRejection(503, "IDEMPOTENCY_WRITE_FAILED", MSG_WRITE_FAILED, retryable=True)


def _exhausted() -> IdempotencyRejection:
    return IdempotencyRejection(503, "IDEMPOTENCY_ATTEMPTS_EXHAUSTED", MSG_EXHAUSTED)


def _closed() -> IdempotencyRejection:
    return IdempotencyRejection(422, "IDEMPOTENCY_KEY_CLOSED", MSG_CLOSED)


def _draining() -> IdempotencyRejection:
    return IdempotencyRejection(503, "IDEMPOTENCY_DRAINING", MSG_DRAINING)


def key_required() -> IdempotencyRejection:
    return IdempotencyRejection(428, "IDEMPOTENCY_KEY_REQUIRED", MSG_KEY_REQUIRED)


def draining_rejection() -> IdempotencyRejection:
    return _draining()


def region_mismatch() -> IdempotencyRejection:
    return IdempotencyRejection(503, "IDEMPOTENCY_REGION_MISMATCH", MSG_REGION)


def unverifiable() -> IdempotencyRejection:
    return IdempotencyRejection(422, "IDEMPOTENCY_KEY_UNVERIFIABLE", MSG_UNVERIFIABLE)


# --- Interruptor --------------------------------------------------------------------------------


def mode() -> str:
    """Modo efectivo. Solo "drain" u "on" (sin distinguir mayusculas ni espacios alrededor) cambian algo; todo lo demas es "off"."""

    raw = getattr(settings, "idempotent_create", "off")
    value = raw.strip().lower() if isinstance(raw, str) else ""

    if value in MODES:
        return value

    if raw not in (None, "") and not _warned["invalid_mode"]:
        _warned["invalid_mode"] = True
        logger.warning("idempotent_create_invalid_mode: se usa off")          # sin el valor recibido

    return "off"


def enabled() -> bool:
    """El alta idempotente se anuncia y admite operaciones nuevas."""

    return mode() == "on"


def honors() -> bool:
    """La cabecera se respeta y existen las rutas de recuperacion."""

    return mode() in ("drain", "on")


def draining() -> bool:
    return mode() == "drain"


def recoverable() -> bool:
    """Se puede consultar y cerrar: drain, on, u off en un entorno con identidad configurada (puede haber operaciones de un periodo en on)."""

    return honors() or bool(job_identity())


def looks_like_key(raw) -> bool:
    return isinstance(raw, str) and _KEY_PATTERN.fullmatch(raw) is not None


def log_startup_mode() -> None:
    """Modo RESUELTO ("off", "drain" u "on"), nunca el valor configurado. La llama app.main una vez por proceso."""

    logger.info("idempotent_create_startup mode=%s", mode())


def job_location() -> str:
    return str(getattr(settings, "idempotent_create_location", "") or "").strip().upper()


# --- Identidad fija -----------------------------------------------------------------------------


def job_identity() -> str:
    return str(getattr(settings, "idempotent_create_identity", "") or "").strip().lower()


def require_identity() -> None:
    """Antes de crear CUALQUIER job (escritor o sello): la identidad efectiva es la configurada. Se comprueba una vez por proceso. Falla cerrado, sin escribir."""

    expected = job_identity()

    if expected and expected in _verified_identity:
        return

    if expected and _monotonic() < _mismatched_identity.get(expected, 0.0):
        raise IdempotencyRejection(503, "IDEMPOTENCY_IDENTITY_MISMATCH", MSG_IDENTITY)

    if expected:
        try:
            rows = bigquery_service.client.query(
                IDENTITY_SQL, job_config=bigquery.QueryJobConfig(maximum_bytes_billed=SEAL_MAX_BYTES), location=job_location(), project=settings.google_cloud_project,
            ).result()
            actual = str(next(iter(rows))["who"]).strip().lower()
        except Exception as error:  # noqa: BLE001
            logger.error("idempotency_identity_unavailable error=%s", type(error).__name__)
            raise state_unknown() from None

        if actual == expected:
            _verified_identity.add(expected)
            return

        _mismatched_identity[expected] = _monotonic() + IDENTITY_MISMATCH_SECONDS

    logger.error("idempotency_identity_mismatch")
    raise IdempotencyRejection(503, "IDEMPOTENCY_IDENTITY_MISMATCH", MSG_IDENTITY)


# --- Clave, operacion y huella ------------------------------------------------------------------


def _keyed_tag(catalog_id: str, head: bytes) -> bytes:
    return hashlib.sha256(b"\n".join((_KEYED_TAG, str(catalog_id).encode("utf-8"), head))).digest()[:4]


def is_keyed_registro_id(catalog_id: str, registro_id) -> bool:
    """¿Este registro lo creo un alta con clave de ESTE catalogo? Forma canonica, UUID version 5 y comprobante. Un UUID v5 ajeno no pasa (salvo colision de 32 bits). No es una firma: quien puede
    escribir en BigQuery podria fabricarlo."""

    try:
        parsed = uuid.UUID(str(registro_id))
    except ValueError:
        return False

    return str(parsed) == registro_id and parsed.version == 5 and parsed.bytes[12:] == _keyed_tag(catalog_id, parsed.bytes[:12])



def parse_key(raw, *, allow_expired: bool = False) -> tuple[str, bool]:
    """(clave, vencida). Formato `epoch_ms.uuid4` en minusculas. Fuera de vigencia: 422, salvo `allow_expired` (consulta de estado)."""

    match = _KEY_PATTERN.fullmatch(raw) if isinstance(raw, str) else None

    if match is None:
        raise IdempotencyRejection(400, "IDEMPOTENCY_KEY_INVALID", MSG_KEY_INVALID)

    now_ms = int(_now() * 1000)
    issued_ms = int(match.group(1))
    expired = now_ms - issued_ms > TTL_MS or issued_ms - now_ms > MAX_SKEW_MS

    if expired and not allow_expired:
        raise IdempotencyRejection(422, "IDEMPOTENCY_KEY_EXPIRED", MSG_KEY_EXPIRED, server_time_ms=now_ms)

    return raw, expired


def parse_recovery_key(raw) -> tuple[str, bool]:
    """(clave, verificable) para CONSULTAR o CERRAR: la vigencia de escritura no aplica. No verificable = fuera del horizonte del historial de jobs."""

    key, _ = parse_key(raw, allow_expired=True)

    return key, abs(int(_now() * 1000) - int(key.split(".", 1)[0])) <= HORIZON_MS


@dataclass(frozen=True)
class Operation:
    """Ambito: version + entorno + catalogo + usuario + clave. La organizacion NO entra: la aisla `authorize_catalog` en cada peticion (el catalog_id es unico)."""

    catalog_id: str
    user_id: str
    key: str

    @property
    def digest(self) -> str:
        environment = str(getattr(settings.environment, "value", settings.environment))
        scope = json.dumps(["v1", environment, str(self.catalog_id), str(self.user_id), self.key], ensure_ascii=False, separators=(",", ":"))

        return hashlib.sha256(scope.encode("utf-8")).hexdigest()

    @property
    def registro_id(self) -> str:
        head = uuid.uuid5(_REGISTRO_NAMESPACE, self.digest).bytes[:12]          # version y variante quedan dentro de estos 12 bytes

        return str(uuid.UUID(bytes=head + _keyed_tag(self.catalog_id, head)))

    @property
    def seal_event_id(self) -> str:
        """auditoria_id del evento que escribe el sello: el mismo en todos sus intentos."""

        return str(uuid.uuid5(_SEAL_EVENT_NAMESPACE, self.digest))

    def job_id(self, attempt: int) -> str:
        return f"{JOB_PREFIX}_{self.digest[:40]}_a{attempt}"


def content_digest(key: str, body) -> str:
    """Huella del cuerpo RECIBIDO (claves ordenadas), salada con la clave para que no sirva para adivinar valores. 60 caracteres: cabe en una etiqueta."""

    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    return hashlib.sha256(f"{key}\n{canonical}".encode("utf-8", "surrogatepass")).hexdigest()[:LABEL_HEX_LENGTH]


# --- Region -------------------------------------------------------------------------------------

_dataset_locations: dict[str, str] = {}


def require_dataset_location(catalog: dict) -> str:
    """La region fija debe ser la del dataset: en otra region el MISMO job_id seria aceptado otra vez. Falla cerrado, sin escribir."""

    expected = job_location()
    reference = f"{catalog['proyecto_bigquery']}.{catalog['dataset_bigquery']}"
    actual = _dataset_locations.get(reference)

    if actual is None:
        try:
            actual = str(bigquery_service.client.get_dataset(reference).location or "").strip().upper()
        except Exception as error:
            logger.error("idempotency_dataset_location_unavailable error=%s", type(error).__name__)
            raise state_unknown() from None

        if actual:
            _dataset_locations[reference] = actual

    if not expected or actual != expected:
        logger.error("idempotency_region_mismatch")
        raise region_mismatch()

    return expected


# --- Estado de un job ---------------------------------------------------------------------------


def classify(job) -> str:
    """running | succeeded | failed (confirmado sin escritura) | unknown. Ante cualquier duda, unknown."""

    try:
        if not (job.labels or {}).get(FINGERPRINT_LABEL):
            return "unknown"

        return job_outcome(job)
    except Exception:  # noqa: BLE001 - un job ilegible es un estado desconocido
        return "unknown"


def is_guarded_script(job) -> bool:
    """CAT-LOOKUP etapa 2: alta protegida = UN script transaccional (BEGIN ... COMMIT) con la etiqueta `cm_txn`. El script entero es el job y su `job_id` es el determinista."""

    try:
        return job.statement_type == "SCRIPT" and (job.labels or {}).get(TXN_LABEL) == "1"
    except Exception:  # noqa: BLE001
        return False


def _script_error_is_rollback(job) -> bool:
    """Un script transaccional terminado con error NO escribio si el error es nuestro RAISE (codigo de referencias), un aborto por concurrencia o una razon sin escritura: en los tres
    casos el COMMIT (ultima sentencia) nunca se ejecuto y la transaccion se revirtio entera. Cualquier otro error (p. ej. `stopped`, interno) queda desconocido y se verifica."""

    error = job.error_result or {}
    message = str(error.get("message", ""))

    return str(error.get("reason", "")) in NO_WRITE_REASONS or rk.code_from_error(Exception(message)) is not None or rc.is_serialization_abort(Exception(message))


def script_rejection(job) -> HTTPException | None:
    """Rechazo estable de un alta protegida que fallo sin escribir: el codigo de referencias del RAISE, o 409 CATALOG_BUSY tras un aborto por concurrencia (el cliente repite con la MISMA
    clave: el intento siguiente solo se crea porque este quedo confirmado sin escritura)."""

    try:
        message = str((job.error_result or {}).get("message", ""))
    except Exception:  # noqa: BLE001
        return None

    code = rk.code_from_error(Exception(message))

    if code is None and rc.is_serialization_abort(Exception(message)):
        code = rk.CATALOG_BUSY

    if code is None:
        return None

    plan = reference_guard.plan_comment(getattr(job, "query", "")) or {}

    return rk.ReferenceKeyRejection(code).about(str(getattr(job, "query", "") or ""), catalog_id=plan.get("catalog"), cause=message)


def job_outcome(job) -> str:
    """Estado de un job de ESCRITURA de una sola sentencia (alta o su auditoria) o de un alta protegida (script transaccional)."""

    try:
        if job.state in ("PENDING", "RUNNING"):
            return "running"

        if job.state != "DONE":
            return "unknown"

        if is_guarded_script(job):
            # El script exige 1 fila del INSERT antes del COMMIT: sin error = confirmado. Con error = revertido si el error lo prueba; si no, desconocido. Las filas afectadas de un script
            # suman los controles y las reservas: no se usan.
            if job.error_result:
                return "failed" if _script_error_is_rollback(job) else "unknown"

            return "succeeded"

        affected = job.num_dml_affected_rows

        if job.error_result:
            reason = str(job.error_result.get("reason", ""))
            return "failed" if reason in NO_WRITE_REASONS and affected in (None, 0) else "unknown"

        return "succeeded" if affected == 1 else "unknown"
    except Exception:  # noqa: BLE001 - un job ilegible es un estado desconocido
        return "unknown"


def audit_table() -> str:
    return f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}.auditoria"


def inspect_job(job, operation, job_id: str) -> str | None:
    """Quien gano un `job_id`: "writer", "seal" o None (ajeno o ilegible: no se concluye nada). Se verifican id, proyecto, region, identidad, tipo, catalogo y etiquetas."""

    try:
        identity = job_identity()
        labels = job.labels or {}

        if (
            job.job_id != job_id
            or job.project != settings.google_cloud_project
            or str(job.location or "").upper() != job_location()
            or job.job_type != "query"
            or not identity
            or str(job.user_email or "").lower() != identity
            or labels.get("catalog") != safe_label_value(operation.catalog_id)
        ):
            return None

        if labels.get(SEAL_LABEL) is not None:
            sealed = (
                labels.get(SEAL_LABEL) == "1" and labels.get("operation") == OP_RECORD_SEAL and labels.get(FINGERPRINT_LABEL) == SEAL_FINGERPRINT
                and job.statement_type in (None, "INSERT") and _insert_target(job) == audit_table()
            )

            return "seal" if sealed else None

        fingerprint = str(labels.get(FINGERPRINT_LABEL) or "")
        writes = labels.get("operation") == OP_RECORD_INSERT and (job.statement_type in (None, "INSERT") or is_guarded_script(job))

        return "writer" if writes and _FINGERPRINT_PATTERN.fullmatch(fingerprint) else None
    except Exception:  # noqa: BLE001 - un job ilegible no tiene ganador conocido
        return None


def _winner(job, operation, job_id: str) -> str:
    kind = inspect_job(job, operation, job_id)

    if kind is None:
        logger.error("idempotency_job_not_verifiable")
        raise state_unknown()

    return kind


def _fetch(job_id: str, *, retries: int = 0):
    """El job, o None si BigQuery no lo conoce. Cualquier otro error: estado desconocido (503)."""

    for attempt in range(retries + 1):
        try:
            return bigquery_service.client.get_job(job_id, project=settings.google_cloud_project, location=job_location())
        except NotFound:
            if attempt < retries:
                _sleep(0.5 * (attempt + 1))
        except Exception as error:
            logger.error("idempotency_job_unreadable error=%s", type(error).__name__)
            raise state_unknown() from None

    return None


def _settle(job, job_id: str):
    """Espera acotada mientras el job siga en curso. Devuelve (estado, job)."""

    deadline = _monotonic() + RUNNING_WAIT_SECONDS
    delay = 0.5
    state = classify(job)

    while state == "running" and _monotonic() < deadline:
        _sleep(delay)
        delay = min(delay * 2, 2.0)
        job = _fetch(job_id)

        if job is None:
            raise state_unknown()

        state = classify(job)

    return state, job


@dataclass(frozen=True)
class Outcome:
    state: str                 # succeeded | in_progress
    replayed: bool = False


def _require_same_content(job, expected: str) -> None:
    """VINCULACION: la clave queda atada al contenido de su primer job. Se llama en cuanto se lee CUALQUIER job de la clave y ANTES de mirar su estado: otro contenido es siempre 422 (exito, en
    curso, fallido, cancelado o ambiguo). Como el intento n+1 solo se crea despues de comprobar aqui el intento n, todos los intentos de una clave llevan el mismo contenido. Si la huella no se
    puede leer no se sabe a que esta vinculada: 503, nunca se supone."""

    try:
        found = (job.labels or {}).get(FINGERPRINT_LABEL)
    except Exception:  # noqa: BLE001 - un job ilegible es un estado desconocido
        found = None

    if not found:
        raise state_unknown()

    if found != expected:
        raise _reused()


def _accept(state: str, replayed: bool) -> Outcome:
    """Resultado de un job vivo o exitoso. El contenido ya se comprobo al leerlo."""

    return Outcome("succeeded", replayed) if state == "succeeded" else Outcome("in_progress")


def _settled_seal(job, job_id: str) -> str:
    """Estado de un sello encontrado por un envio: espera acotada si sigue en curso. Solo `succeeded` cierra."""

    state = classify(job)

    return _settle(job, job_id)[0] if state == "running" else state


def _after_every_attempt(seal_failed: bool) -> IdempotencyRejection:
    """No queda ningun id. Si entre ellos hubo un sello fallido, no se autoriza otra clave desde aqui: el cierre debe asegurar antes su evento."""

    return state_unknown() if seal_failed else _exhausted()


def _resolve_after_error(operation, job_id: str, expected: str, attempt: int, wait: bool, budget: HTTPException | None = None, seal_failed: bool = False) -> Outcome:
    """El envio o la espera lanzaron algo distinto de Conflict: decide el ESTADO del job, nunca el tipo de excepcion. Aqui jamas se crea otro job."""

    job = _fetch(job_id, retries=NOT_FOUND_RETRIES)

    if job is None:                                 # pudo no haber llegado, o llegar despues: solo es seguro repetir la MISMA clave (mismo job_id)
        raise state_unknown() from None

    if _winner(job, operation, job_id) == "seal":
        state = _settled_seal(job, job_id)

        if state == "succeeded":
            raise _closed() from None

        if state == "running":
            return Outcome("in_progress")

        raise state_unknown() from None

    _require_same_content(job, expected)
    state, job = _settle(job, job_id) if wait else (classify(job), job)

    if state in ("succeeded", "running"):
        return _accept(state, replayed=False)

    if state == "failed":
        if attempt >= MAX_ATTEMPTS:
            raise _after_every_attempt(seal_failed) from None

        if budget is not None:                      # mismo rechazo que sin clave
            raise budget

        rejection = script_rejection(job) if is_guarded_script(job) else None

        if rejection is not None:                   # alta protegida rechazada sin escribir: mismo codigo que sin clave (nunca se reintenta aqui ni se crea otro job)
            raise rejection from None

        raise _write_failed() from None

    raise state_unknown() from None


def execute(operation: Operation, expected_fingerprint: str, submit) -> Outcome:
    """`submit(job_id, location)` envia la escritura y devuelve el job. Como mucho UN job nuevo por peticion llega a ejecutarse."""

    location = job_location()
    seal_failed = False

    for attempt in range(1, MAX_ATTEMPTS + 1):
        job_id = operation.job_id(attempt)
        parse_key(operation.key)                    # la vigencia de escritura se comprueba otra vez JUSTO antes de enviar: una peticion lenta no escribe tarde

        try:
            job = submit(job_id, location)
        except Conflict:                            # camino normal: otra peticion, el reintento HTTP de la libreria o un cierre ya tomaron este id
            existing = _fetch(job_id, retries=NOT_FOUND_RETRIES)

            if existing is None:
                raise state_unknown() from None

            if _winner(existing, operation, job_id) == "seal":
                state = _settled_seal(existing, job_id)

                if state == "succeeded":
                    raise _closed() from None

                if state == "running":
                    return Outcome("in_progress")

                if state == "failed":                   # ese cierre no llego a ocurrir: el sello solo consumio su id
                    seal_failed = True
                    continue

                raise state_unknown() from None

            _require_same_content(existing, expected_fingerprint)
            state, existing = _settle(existing, job_id)

            if state in ("succeeded", "running"):
                return _accept(state, replayed=True)

            if state != "failed":
                if lookup(operation)[0] == "closed":     # ambiguo ya verificado y sellado por un cierre posterior
                    raise _closed() from None

                raise state_unknown() from None

            continue                                # fallo CONFIRMADO sin escritura: solo uno ganara el siguiente id
        except Exception:                           # el tipo de la excepcion no decide nada: decide el estado del job
            return _resolve_after_error(operation, job_id, expected_fingerprint, attempt, wait=True, seal_failed=seal_failed)

        try:
            job.result(timeout=RUNNING_WAIT_SECONDS, job_retry=None)
        except QueryBudgetExceeded as budget:
            return _resolve_after_error(operation, job_id, expected_fingerprint, attempt, wait=False, budget=budget, seal_failed=seal_failed)
        except Exception:
            return _resolve_after_error(operation, job_id, expected_fingerprint, attempt, wait=False, seal_failed=seal_failed)

        if classify(job) != "succeeded":
            return _resolve_after_error(operation, job_id, expected_fingerprint, attempt, wait=False, seal_failed=seal_failed)

        _require_same_content(job, expected_fingerprint)
        return _accept("succeeded", replayed=False)

    raise _after_every_attempt(seal_failed)


def lookup(operation: Operation) -> tuple[str, object]:
    """SOLO LECTURA (nunca envia nada): (not_found | succeeded | in_progress | closing | failed | unknown | closed, job). `job` es el ultimo ESCRITOR (fija el contenido de la clave) o None.
    `failed` = los escritores conocidos fallaron sin escribir. `closing` = hay un sello en curso. `closed` = ya no puede escribir: hay un sello con exito, o los cinco intentos fallaron y ninguno
    era un sello (con un sello fallido entre ellos solo `close` puede declararlo, tras asegurar el evento)."""

    last, ambiguous, failures, seals_failed, ambiguous_seal = None, None, 0, 0, False

    for attempt in range(1, MAX_ATTEMPTS + 1):
        job_id = operation.job_id(attempt)
        job = _fetch(job_id)

        if job is None:
            break

        kind = inspect_job(job, operation, job_id)

        if kind is None:
            return "unknown", job

        state = classify(job)

        if kind == "seal":
            if state == "succeeded":                # un sello solo se coloca tras comprobar todos los ids anteriores
                return "closed", job

            if state == "running":
                return "closing", None

            if state == "failed":
                failures, seals_failed = failures + 1, seals_failed + 1
            else:
                ambiguous_seal = True

            continue

        if state == "failed":
            last, failures = job, failures + 1
        elif state == "unknown":                    # puede haber un sello posterior (el cierre lo verifico contra la tabla)
            ambiguous = job
        else:
            return ("in_progress" if state == "running" else state), job

    if ambiguous is not None or ambiguous_seal:
        return "unknown", ambiguous

    if failures == MAX_ATTEMPTS:
        return ("failed" if seals_failed else "closed"), last

    return ("failed", last) if last is not None else ("not_found", None)


def resolve_without_writing(operation: Operation, expected_fingerprint: str) -> Outcome:
    """off o drain: NUNCA crea un job escritor. Responde lo que ya existe."""

    state, job = lookup(operation)

    if state == "closed":
        raise _closed()

    if state == "closing":
        return Outcome("in_progress")

    if job is None:
        if state == "unknown":
            raise state_unknown()

        raise _draining()

    _require_same_content(job, expected_fingerprint)

    if state in ("succeeded", "in_progress"):
        return _accept("succeeded" if state == "succeeded" else "running", replayed=True)

    if state == "failed":
        raise _draining()

    raise state_unknown()


# --- Cierre -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SealStatement:
    """El INSERT del evento RECORD_OPERATION_CLOSED que escribe el sello. `confirmed()` se llama una vez, y solo si el sello creado por ESTA peticion termino con exito."""

    sql: str
    parameters: list
    confirmed: object


def _submit_seal(operation: Operation, job_id: str, seal: SealStatement) -> bool:
    """Intenta tomar el id con el sello (jobs.insert). El resultado NO decide el cierre: lo decide quien aparece despues bajo ese id. True solo si jobs.insert acepto ESTE envio."""

    config = build_job_config(OP_RECORD_SEAL, kind="dml", max_bytes=SEAL_MAX_BYTES, catalog_id=operation.catalog_id, query_parameters=seal.parameters)
    config.labels = {**config.labels, SEAL_LABEL: "1", FINGERPRINT_LABEL: SEAL_FINGERPRINT}

    try:
        bigquery_service.client.query(seal.sql, job_config=config, job_id=job_id, location=job_location(), project=settings.google_cloud_project, job_retry=None)
    except Conflict:
        return False                                # alguien ya tiene el id: se lee quien es
    except Exception as error:  # noqa: BLE001 - respuesta perdida o rechazo: se lee el id
        logger.warning("idempotency_seal_submit_error error=%s", type(error).__name__)
        return False

    return True


def row_exists(target: str, value: str, column: str = "registro_id") -> bool:
    """¿La fila esta en la tabla a la que apuntaba SU job? Cualquier duda: estado desconocido."""

    try:
        config = build_job_config(OP_RECORD_VERIFY, query_parameters=[bigquery.ScalarQueryParameter("id", "STRING", value)])
        rows = bigquery_service.client.query(f"SELECT COUNT(*) AS total FROM `{target}` WHERE `{column}` = @id", job_config=config).result()

        return int(next(iter(rows))["total"]) > 0
    except Exception as error:  # noqa: BLE001
        logger.error("idempotency_row_check_failed error=%s", type(error).__name__)
        raise state_unknown() from None


def _terminal_with_error(job) -> bool:
    try:
        if is_guarded_script(job):                  # transaccion: con error nada quedo confirmado; las filas del script no son evidencia
            return job.state == "DONE" and bool(job.error_result)

        return job.state == "DONE" and bool(job.error_result) and job.num_dml_affected_rows in (None, 0)
    except Exception:  # noqa: BLE001
        return False


def _insert_target(job) -> str | None:
    text = str(getattr(job, "query", "") or "")

    if is_guarded_script(job):                      # la tabla destino del alta protegida va en la estructura del script (primera linea), validada como `p.d.t`
        plan = reference_guard.plan_comment(text) or {}
        target = str(plan.get("target") or "")

        return target if plan.get("op") == "insert" and _TABLE_PATH.fullmatch(target) else None

    match = _INSERT_TARGET.match(text)

    return match.group(1) if match else None


def close(operation: Operation, seal: SealStatement, create_audited) -> str:
    """closed | succeeded | in_progress | exhausted | exhausted_unaudited. 503 si no se puede probar. Idempotente.
      * closed: un sello con exito confirmado (su evento de auditoria quedo escrito en el mismo job);
      * exhausted / exhausted_unaudited: los cinco ids estan probados sin escritura y no existe un sexto. La segunda incluye algun sello fallido: quien llama debe asegurar el evento antes de
        declarar el cierre.

    Recorre los ids EN ORDEN, como un escritor: en el primer id libre coloca el sello, y como mucho UNO por llamada (un sello que falla no gasta en la misma llamada los ids restantes). No salta un
    job en curso ni lo cancela. Un job terminado con un error no confirmado solo se supera si ademas su fila no esta en la tabla a la que apuntaba (y, para un escritor, tampoco consta su
    CREATE_RECORD: un registro ya eliminado no se toma por no creado)."""

    seal_failed = False

    for attempt in range(1, MAX_ATTEMPTS + 1):
        job_id = operation.job_id(attempt)
        job = _fetch(job_id)
        sealed_here = job is None
        accepted_here = False

        if sealed_here:
            accepted_here = _submit_seal(operation, job_id, seal)
            job = _fetch(job_id, retries=NOT_FOUND_RETRIES)

            if job is None:
                raise state_unknown()

        kind = _winner(job, operation, job_id)
        state = classify(job)

        if kind == "seal":
            if state == "running":
                state, job = _settle(job, job_id)

            if state == "running":
                return "in_progress"

            if state == "unknown":
                target = _insert_target(job)

                if not _terminal_with_error(job) or target is None:
                    raise state_unknown()

                state = "succeeded" if row_exists(target, operation.seal_event_id, "auditoria_id") else "failed"

            if state == "succeeded":
                if accepted_here:                   # solo quien creo el job: sin copias independientes repetidas
                    seal.confirmed()

                return "closed"

            seal_failed = True

            if sealed_here:                         # sin evidencia de cierre: se reintenta en otra llamada
                raise state_unknown()

            continue

        if state == "running":
            return "in_progress"

        if state == "succeeded":
            return "succeeded"

        if state == "unknown":
            target = _insert_target(job)

            if not _terminal_with_error(job) or target is None:
                raise state_unknown()

            if row_exists(target, operation.registro_id) or create_audited():
                return "succeeded"

    return "exhausted_unaudited" if seal_failed else "exhausted"


def create(operation: Operation, expected_fingerprint: str, prepare) -> Outcome:
    """`prepare()` valida y arma la escritura; devuelve `submit`. Si la validacion o el preflight fallan, antes de responder el error se mira si la operacion YA existe (el esquema pudo
    cambiar despues de un alta correcta): un alta creada responde exito."""

    try:
        submit = prepare()
    except Exception:
        state, job = lookup(operation)

        if state == "closed":                        # antes de comparar huellas: un sello no es "otro contenido"
            raise _closed() from None

        if state == "closing":
            return Outcome("in_progress")

        if job is not None:                          # clave ya vinculada: otro contenido es 422 tambien cuando ademas no valida
            _require_same_content(job, expected_fingerprint)

        if state in ("succeeded", "in_progress"):
            return _accept("succeeded" if state == "succeeded" else "running", replayed=True)

        if state == "unknown":
            raise state_unknown() from None

        raise                                       # el error ORIGINAL de validacion o preflight

    return execute(operation, expected_fingerprint, submit)
