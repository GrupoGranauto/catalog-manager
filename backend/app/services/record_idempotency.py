"""PHASE-4A / E2: idempotencia del ALTA NORMAL de registros con un `job_id` determinista de BigQuery. Sin tablas ni columnas nuevas.

APAGADO por defecto. Interruptor IDEMPOTENT_CREATE=off|on (se lee al arrancar). Un valor no reconocido equivale a `off`. Con `off` la cabecera se ignora y el alta es la de siempre.

Garantia: una clave valida produce como maximo UN registro. NO impide capturar lo mismo con OTRA clave.

Como funciona: `job_id` = cm_ins_v1_{hash del ambito}_a{n}. BigQuery no admite dos jobs con el mismo id en una region (por eso la region es FIJA y se comprueba contra la del dataset), asi que de
N envios de una clave solo uno crea el job. Los demas leen ese job. Reglas que NO se relajan:
  * la clave queda ATADA al contenido de su primer job: otro contenido es 422 en cualquier estado (exito, en curso, fallo confirmado, cancelado o ambiguo). Sin ningun job (rechazo de validacion o corte
    antes de crearlo) no hay vinculo, y el primer job que BigQuery acepte lo fija;
  * solo se crea el intento n+1 cuando el job n esta DONE con un error de una razon CONFIRMADA como "sin escritura" (`NO_WRITE_REASONS`) y sin filas afectadas;
  * si el estado no se puede confirmar (job ilegible, inexistente tras un error, razon no confirmada, exito sin exactamente 1 fila) se responde 503 y NUNCA se crea otro job;
  * en la peticion que ve fallar SU propio job no se reintenta: el siguiente intento lo pide el cliente con la misma clave;
  * `job_retry=None` siempre: la libreria no debe reejecutar un job con id propio.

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

from app.config import settings
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import QueryBudgetExceeded

logger = logging.getLogger("app.idempotency")

HEADER = "Idempotency-Key"
MODES = ("off", "on")

TTL_MS = 24 * 60 * 60 * 1000
MAX_SKEW_MS = 10 * 60 * 1000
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

_KEY_PATTERN = re.compile(r"(\d{13})\.[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")

# Reloj y espera sustituibles en pruebas.
_now = time.time
_monotonic = time.monotonic
_sleep = time.sleep

_warned = {"invalid_mode": False}

MSG_KEY_INVALID = "La clave de idempotencia no es valida."
MSG_KEY_EXPIRED = "La clave de idempotencia esta fuera de su vigencia. Revisa la lista antes de capturar de nuevo."
MSG_KEY_REUSED = "Esta clave ya se uso con otro contenido. No se guardo nada nuevo."
MSG_STATE_UNKNOWN = "No pudimos confirmar si el registro se guardo. Reintenta con la misma clave."
MSG_WRITE_FAILED = "El registro no se guardo. Puedes reintentar con la misma clave."
MSG_EXHAUSTED = "El registro no se guardo tras varios intentos."
MSG_REGION = "La configuracion de region del catalogo no permite garantizar un alta sin duplicados."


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


# --- Interruptor --------------------------------------------------------------------------------


def mode() -> str:
    """Modo efectivo. Solo "on" (sin distinguir mayusculas ni espacios alrededor) activa; todo lo demas es "off"."""

    raw = getattr(settings, "idempotent_create", "off")
    value = raw.strip().lower() if isinstance(raw, str) else ""

    if value in MODES:
        return value

    if raw not in (None, "") and not _warned["invalid_mode"]:
        _warned["invalid_mode"] = True
        logger.warning("idempotent_create_invalid_mode: se usa off")          # sin el valor recibido

    return "off"


def enabled() -> bool:
    return mode() == "on"


def log_startup_mode() -> None:
    """Modo RESUELTO ("off" u "on"), nunca el valor configurado. La llama app.main una vez por proceso."""

    logger.info("idempotent_create_startup mode=%s", mode())


def job_location() -> str:
    return str(getattr(settings, "idempotent_create_location", "") or "").strip().upper()


# --- Clave, operacion y huella ------------------------------------------------------------------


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
        return str(uuid.uuid5(_REGISTRO_NAMESPACE, self.digest))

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
        raise IdempotencyRejection(503, "IDEMPOTENCY_REGION_MISMATCH", MSG_REGION)

    return expected


# --- Estado de un job ---------------------------------------------------------------------------


def classify(job) -> str:
    """running | succeeded | failed (confirmado sin escritura) | unknown. Ante cualquier duda, unknown."""

    try:
        if not (job.labels or {}).get(FINGERPRINT_LABEL):
            return "unknown"

        if job.state in ("PENDING", "RUNNING"):
            return "running"

        if job.state != "DONE":
            return "unknown"

        affected = job.num_dml_affected_rows

        if job.error_result:
            reason = str(job.error_result.get("reason", ""))
            return "failed" if reason in NO_WRITE_REASONS and affected in (None, 0) else "unknown"

        return "succeeded" if affected == 1 else "unknown"
    except Exception:  # noqa: BLE001 - un job ilegible es un estado desconocido
        return "unknown"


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


def _resolve_after_error(job_id: str, expected: str, attempt: int, wait: bool, budget: HTTPException | None = None) -> Outcome:
    """El envio o la espera lanzaron algo distinto de Conflict: decide el ESTADO del job, nunca el tipo de excepcion. Aqui jamas se crea otro job."""

    job = _fetch(job_id, retries=NOT_FOUND_RETRIES)

    if job is None:                                 # pudo no haber llegado, o llegar despues: solo es seguro repetir la MISMA clave (mismo job_id)
        raise state_unknown() from None

    _require_same_content(job, expected)
    state, job = _settle(job, job_id) if wait else (classify(job), job)

    if state in ("succeeded", "running"):
        return _accept(state, replayed=False)

    if state == "failed":
        if attempt >= MAX_ATTEMPTS:
            raise _exhausted() from None

        if budget is not None:                      # mismo rechazo que sin clave
            raise budget

        raise _write_failed() from None

    raise state_unknown() from None


def execute(operation: Operation, expected_fingerprint: str, submit) -> Outcome:
    """`submit(job_id, location)` envia la escritura y devuelve el job. Como mucho UN job nuevo por peticion llega a ejecutarse."""

    location = job_location()

    for attempt in range(1, MAX_ATTEMPTS + 1):
        job_id = operation.job_id(attempt)

        try:
            job = submit(job_id, location)
        except Conflict:                            # camino normal: otra peticion (o el reintento HTTP de la libreria) ya creo este job
            existing = _fetch(job_id, retries=NOT_FOUND_RETRIES)

            if existing is None:
                raise state_unknown() from None

            _require_same_content(existing, expected_fingerprint)
            state, existing = _settle(existing, job_id)

            if state in ("succeeded", "running"):
                return _accept(state, replayed=True)

            if state != "failed":
                raise state_unknown() from None

            continue                                # fallo CONFIRMADO sin escritura: solo uno ganara el siguiente id
        except Exception:                           # el tipo de la excepcion no decide nada: decide el estado del job
            return _resolve_after_error(job_id, expected_fingerprint, attempt, wait=True)

        try:
            job.result(timeout=RUNNING_WAIT_SECONDS, job_retry=None)
        except QueryBudgetExceeded as budget:
            return _resolve_after_error(job_id, expected_fingerprint, attempt, wait=False, budget=budget)
        except Exception:
            return _resolve_after_error(job_id, expected_fingerprint, attempt, wait=False)

        if classify(job) != "succeeded":
            return _resolve_after_error(job_id, expected_fingerprint, attempt, wait=False)

        _require_same_content(job, expected_fingerprint)
        return _accept("succeeded", replayed=False)

    raise _exhausted()


def lookup(operation: Operation) -> tuple[str, object]:
    """SOLO LECTURA (nunca envia nada): (not_found | succeeded | in_progress | failed | unknown, job). `failed` = todos los intentos conocidos fallaron sin escribir."""

    last = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        job = _fetch(operation.job_id(attempt))

        if job is None:
            break

        state = classify(job)

        if state == "failed":
            last = job
            continue

        return ("in_progress" if state == "running" else state), job

    return ("failed", last) if last is not None else ("not_found", None)


def create(operation: Operation, expected_fingerprint: str, prepare) -> Outcome:
    """`prepare()` valida y arma la escritura; devuelve `submit`. Si la validacion o el preflight fallan, antes de responder el error se mira si la operacion YA existe (el esquema pudo
    cambiar despues de un alta correcta): un alta creada responde exito."""

    try:
        submit = prepare()
    except Exception:
        state, job = lookup(operation)

        if job is not None:                          # clave ya vinculada: otro contenido es 422 tambien cuando ademas no valida
            _require_same_content(job, expected_fingerprint)

        if state in ("succeeded", "in_progress"):
            return _accept("succeeded" if state == "succeeded" else "running", replayed=True)

        if state == "unknown":
            raise state_unknown() from None

        raise                                       # el error ORIGINAL de validacion o preflight

    return execute(operation, expected_fingerprint, submit)
