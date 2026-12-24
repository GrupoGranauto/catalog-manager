"""E3.2: guardado diferido del alta con fotografia (docs/adr-e3-alta-con-fotografia.md, seccion "Diseno E3.2").

Responde cuando la RECEPCION es durable, no cuando el registro esta confirmado: la fila de operacion (`RECEIVED`) guarda los datos del registro (`datos`) y la foto queda verificada en el
almacenamiento con un nombre temporal estable. Desde ahi CUALQUIER instancia la termina con los pasos de E3.1 (renombrar y confirmar en UNA transaccion: registro, auditoria y fin de la operacion).
Nada depende de la memoria del proceso que la recibio; la memoria solo evita lecturas.

  IMAGE_OPERATIONS  IMAGE_OPERATIONS_DEFERRED   altas nuevas                          recibidas
  off               cualquiera                  como siempre                          no avanzan (retirar siempre pasando por drain)
  drain             cualquiera                  no se admiten                         terminan
  on                off                         sincronas (E3.1)                      terminan
  on                on                          diferidas (catalogos sin llaves ni referencias)   terminan

Vigencia 24 h desde la recepcion (la fija BigQuery y la confirmacion la exige). Reintentos automaticos 10 min; despues, reanudacion explicita (nueva ventana de 10 min, sin ampliar la vigencia).
`datos` se vacia al confirmar, cancelar definitivamente, revocar permisos o vencer. Sin barridos periodicos: una lectura al arrancar y las consultas de estado.
"""

import copy
import itertools
import json
import logging
import random
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass

from fastapi import HTTPException

from app.config import settings
from app.environments import Environment
from app.services import image_journal as journal, image_operation_storage as storage, image_operations as ops, record_idempotency
from app.services.audit_service import AuditAction
from app.services.auth_service import auth_service
from app.services.image_journal import Operation
from app.utils import parallel
from app.utils.audit_archive import emit_archive
from app.utils.authorization import Permission, authorize_catalog

logger = logging.getLogger("app.image_deferred")

# --- plazos aprobados ------------------------------------------------------------------------------------------------------------------------

VIGENCIA_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 10 * 60
RESUME_GAP_SECONDS = 20
MAX_RESUMES = 5
FINISH_SLOTS = 8                                # terminaciones simultaneas por proceso
STARTUP_JITTER_SECONDS = (5.0, 15.0)
DISCOVER_LIMIT = 20
MAX_DISCOVER_CHAIN = 5

# --- clasificacion de resultados --------------------------------------------------------------------------------------------------------------

TRANSIENT = {"STORAGE": "retry", "UNCONFIRMED": "retry", "TIMEOUT": "retry"}              # se reintentan solos dentro de la ventana
RECOVERABLE = {"RETRIES_EXHAUSTED": "retry", "NAME_BUSY": "retry", "NAME_CONFLICT": "edit", "DATA_INVALID": "edit"}   # esperan a la persona: conservan datos y foto hasta vencer
DEFINITIVE = ("PERMISSION_REVOKED", "USER_INACTIVE", "CATALOG_UNAVAILABLE", "EXPIRED", "PHOTO_MISSING", "SUPERSEDED")                  # se cancelan y se elimina el dato

MESSAGES = {
    "RETRIES_EXHAUSTED": "No pudimos terminar de guardar el registro. Tus datos y tu foto siguen guardados: vuelve a guardar para reanudar.",
    "NAME_BUSY": "Otra captura está usando ese nombre de foto. Vuelve a guardar en unos minutos para reanudar.",
    "NAME_CONFLICT": "Ya existe una foto con ese nombre que no pertenece a este registro. Corrige el dato que nombra la foto y vuelve a guardar.",
    "DATA_INVALID": "Los datos ya no cumplen las reglas del catálogo. Corrígelos y vuelve a guardar.",
    "PERMISSION_REVOKED": "Ya no tienes permiso para guardar en este catálogo. El registro no se creó y se eliminaron los datos recibidos.",
    "USER_INACTIVE": "Tu acceso ya no está activo. El registro no se creó y se eliminaron los datos recibidos.",
    "CATALOG_UNAVAILABLE": "El catálogo ya no admite este alta. El registro no se creó y se eliminaron los datos recibidos.",
    "EXPIRED": "Pasaron 24 horas sin poder guardar el registro. No se creó y se eliminaron los datos recibidos. Vuelve a capturarlo.",
    "PHOTO_MISSING": "La foto recibida ya no está disponible. El registro no se creó. Vuelve a capturarlo.",
    "SUPERSEDED": "Este envío se sustituyó por otro con datos corregidos.",
}

MSG_DEFERRED_UNAVAILABLE = "Este catálogo no admite el guardado diferido de la foto."
MSG_REPLACE_UNAVAILABLE = "El envío que querías sustituir ya no se puede sustituir."
MSG_REPLACED_SAVED = "El envío anterior ya se guardó. Revisa el registro antes de volver a capturarlo."
MSG_RESUME_LIMIT = "Se alcanzó el límite de reanudaciones de este envío. Vuelve a capturarlo."
MSG_RESUME_SOON = "Espera unos segundos antes de reanudar de nuevo."
MSG_NOT_RECOVERABLE = "Este envío ya no se puede recuperar."
MSG_RECEIVED = "Recibimos tu registro y tu foto. Se están guardando."


class ConfigurationRejected(RuntimeError):
    """Plazos propios fuera de desarrollo, negativos o mayores que los aprobados: la aplicacion no arranca."""


@dataclass(frozen=True)
class Windows:
    vigencia: int
    retry: int
    gap: int


_warned = {"invalid_mode": False}
_clock = time.time                                   # reloj de las ventanas de reintento; las pruebas lo controlan
_sleep = time.sleep


def mode() -> str:
    raw = getattr(settings, "image_operations_deferred", "off")
    value = raw.strip().lower() if isinstance(raw, str) else ""

    if value in ("on", "off"):
        return value

    if raw not in (None, "") and not _warned["invalid_mode"]:
        _warned["invalid_mode"] = True
        logger.warning("image_operations_deferred_invalid_mode: se usa off")

    return "off"


def accepts_new() -> bool:
    """Altas NUEVAS diferidas: E3 encendida Y esta bandera encendida."""

    return ops.enabled() and mode() == "on"


def finishes() -> bool:
    """Las ya recibidas siguen avanzando aunque esta bandera se apague (on o drain de E3)."""

    return ops.honors()


def windows() -> Windows:
    custom = (settings.image_deferred_vigencia_seconds, settings.image_deferred_retry_seconds, settings.image_deferred_resume_gap_seconds)
    limits = (VIGENCIA_SECONDS, RETRY_SECONDS, 3600)

    if any(value < 0 for value in custom) or any(value > limit for value, limit in zip(custom, limits, strict=True)):
        raise ConfigurationRejected("Los plazos de E3.2 no pueden ser negativos ni mayores que los aprobados")

    if any(custom) and Environment.parse(settings.environment) is not Environment.DEVELOPMENT:
        raise ConfigurationRejected("Los plazos propios de E3.2 solo se admiten con ENVIRONMENT=development")

    return Windows(custom[0] or VIGENCIA_SECONDS, custom[1] or RETRY_SECONDS, custom[2] or RESUME_GAP_SECONDS)


def log_startup_mode() -> None:
    windows()                                         # rechaza la configuracion invalida ANTES de atender nada
    logger.info("image_deferred_startup mode=%s", mode())


# --- helpers ------------------------------------------------------------------------------------------------------------------------------------


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


def _parse(text: str | None) -> dict | None:
    try:
        value = json.loads(text) if text else None
    except ValueError:
        return None

    return value if isinstance(value, dict) and value.get("v") == 1 else None


def _identifier(catalog_id: str, actor: str, key: str) -> str:
    return ops._stable_id("operacion", catalog_id, actor, key)


def _rejection(status: int, code: str, message: str, retryable: bool = False) -> ops.Rejection:
    return ops.Rejection(status, code, message, retryable)


_inflight_users: dict[str, Future] = {}
_inflight_lock = threading.Lock()


def _fresh_user(usuario_id: str) -> dict | None:
    """Lectura ACTUAL (sin cache de sesion) de la persona. Las terminaciones simultaneas de la misma persona comparten UNA lectura en curso; nada se guarda despues."""

    with _inflight_lock:
        future = _inflight_users.get(usuario_id)
        owner = future is None

        if owner:
            future = _inflight_users[usuario_id] = Future()

    if owner:
        try:
            future.set_result(auth_service.resolve_fresh_user(usuario_id))
        except BaseException as error:  # noqa: BLE001
            future.set_exception(error)
        finally:
            with _inflight_lock:
                _inflight_users.pop(usuario_id, None)

    found = future.result()

    return copy.deepcopy(found)


def authorize_fresh(usuario_id: str, catalog_id: str) -> tuple[dict, dict]:
    """(usuario, catalogo) con permisos ACTUALES de escribir y subir fotos. 403 si la persona ya no puede; 404 si el catalogo ya no existe."""

    user = _fresh_user(usuario_id)

    if user is None:
        raise HTTPException(status_code=403, detail="Sin acceso")

    catalog = authorize_catalog(user, catalog_id, Permission.WRITE_RECORDS, load_catalog=True).catalog
    authorize_catalog(user, catalog_id, Permission.UPLOAD_IMAGE)

    return user, catalog


# --- recepcion ----------------------------------------------------------------------------------------------------------------------------------


_loaded = time.monotonic()                     # aproxima el arranque del proceso, para reconocer la recepcion en frio
_receptions_seen = itertools.count()


class Stages:
    """Milisegundos por tramo de UNA recepcion. Solo nombres de tramo, cifras e indicadores: ningun dato, clave, persona, catalogo ni ruta."""

    def __init__(self):
        self.started = self.last = time.perf_counter()
        self.uptime = time.monotonic() - _loaded
        self.marks: dict[str, float] = {}

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        self.marks[name] = self.marks.get(name, 0.0) + (now - self.last) * 1000
        self.last = now

    def log(self, outcome: str, replacement: bool) -> None:
        parts = " ".join(f"{name}_ms={value:.0f}" for name, value in self.marks.items())
        logger.info("image_deferred_reception outcome=%s replacement=%d first=%d uptime_s=%.1f total_ms=%.0f %s", outcome, replacement, next(_receptions_seen) == 0, self.uptime,
                    (time.perf_counter() - self.started) * 1000, parts)


def receive(catalog: dict, fields, data: dict, upload_digest: str, content: bytes, extension: str, user: dict, raw_key: str, replaces_key: str | None = None, stages: Stages | None = None) -> dict:
    """Recibe el alta de forma persistente y devuelve {"state": "received"|"in_progress"|"succeeded", ...}. Quien llama ya autorizo y proceso la imagen."""

    stages, outcome = stages or Stages(), "error"

    try:
        result = _accept(catalog, fields, data, upload_digest, content, extension, user, raw_key, replaces_key, stages)
        outcome = result["state"]

        return result
    finally:
        stages.log(outcome, bool(replaces_key))


def _accept(catalog: dict, fields, data: dict, upload_digest: str, content: bytes, extension: str, user: dict, raw_key: str, replaces_key: str | None, stages: Stages) -> dict:
    from app.services.catalog_service import catalog_service

    wnd = windows()
    deadline = time.monotonic() + journal.LEASE_SECONDS - ops.SAFETY_SECONDS
    key, _ = record_idempotency.parse_key(raw_key)
    catalog_id, actor = catalog["catalogo_id"], user["usuario_id"]
    field = ops.image_fields(fields)[0]["nombre_campo"]
    filename = ops.image_name(catalog, data, extension)
    values = {**data, field: filename}
    identifier = _identifier(catalog_id, actor, key)
    record_id = ops._stable_id("registro", identifier)
    old_id = None

    if replaces_key:
        old_key, _ = record_idempotency.parse_key(replaces_key, allow_expired=True)
        old_id = _identifier(catalog_id, actor, old_key)

    opened: list = []
    tasks = [parallel.submit(journal.get, identifier), parallel.submit(catalog_service.prepare_record_insert, catalog_id, values, actor, record_id, one_fetch=True, executor=ops._pool)]

    replaced = parallel.submit(_replaceable, old_id, catalog, actor) if old_id else None

    try:
        folder = ops.folder_for(catalog_service.get_organization(catalog["organizacion_id"]), catalog)
        operation = Operation(
            identifier, journal.CREATE, catalog["organizacion_id"], catalog_id, actor, record_id, ops._digest(values, upload_digest), folder.root, folder.path, field, filename,
            sha256=storage.digest(content), bytes=len(content), reemplaza=old_id,
        )
        tasks += [parallel.submit(ops._open_storage, operation, opened, executor=ops._pool), parallel.submit(ops._assert_unreferenced, operation)]
        envelope = {"v": 1, "clave": key, "usuario_id": actor, "valores": values, "extension": extension, "tamano": len(content), "huella": operation.huella, "reanudaciones": 0, "ultima_reanudacion": 0,
                    "ventana_hasta": 0}

        return _receive(operation, *tasks, content, deadline, user, envelope, wnd, replaced, stages)
    finally:
        for pending in tasks + ([replaced] if replaced else []):
            pending.wait()                                 # su resultado ya no importa

        for connection in opened:
            connection.close()


def _replaceable(old_id: str, catalog: dict, actor: str):
    """La operacion que esta sustituiria: de la misma persona, organizacion y catalogo, recibida y vigente. Si ya se confirmo no se crea nada."""

    current = journal.load_replaceable(old_id)
    found = current.operation if current else None

    if found is not None and found.estado in journal.CONFIRMED and (found.usuario_id, found.catalogo_id) == (actor, catalog["catalogo_id"]):
        raise _rejection(409, "IMAGE_REPLACED_ALREADY_SAVED", MSG_REPLACED_SAVED)

    if found is None or (found.usuario_id, found.organizacion_id, found.catalogo_id) != (actor, catalog["organizacion_id"], catalog["catalogo_id"]) or found.estado != journal.RECEIVED:
        raise _rejection(409, "IMAGE_REPLACE_UNAVAILABLE", MSG_REPLACE_UNAVAILABLE)

    if current.vencida:
        raise _rejection(409, "IMAGE_REPLACE_UNAVAILABLE", MSG_REPLACE_UNAVAILABLE)

    return found, current.vence_en


def _receive(operation: Operation, existing, insert, remote, unreferenced, content: bytes, deadline: float, user: dict, envelope: dict, wnd: Windows, replaced, stages: Stages) -> dict:
    connection = None

    with journal.expect_reception() as receiving, journal.expect_reservation() as seat:
        found = existing.get()
        old = old_vence = None

        # Solo si esta peticion todavia puede recibir: repetir una sustitucion YA aceptada devuelve su estado, aunque la anterior ya no exista.
        if replaced is not None and (found is None or found.estado == journal.RESERVED):
            old, old_vence = replaced.get()

        if found is None:
            if not accepts_new():
                raise ops.Rejection(503, "IMAGE_OPERATIONS_DRAINING", ops.MSG_DRAINING)

            if insert.get().get("guarded") is not None:                    # llaves o referencias: fuera de E3.2 v1
                raise _rejection(409, "IMAGE_DEFERRED_UNAVAILABLE", MSG_DEFERRED_UNAVAILABLE)

            connection = remote.get()

            if unreferenced.ready():
                unreferenced.get()

            stages.mark("reads")
            reservation = ops._reserve(operation, seat)
            stages.mark("reserve")

            if reservation.kind == "name_taken":
                raise ops._conflict(busy=True)

            found = reservation.operation if reservation.kind == "existing" else None

        if found is not None:
            stages.mark("reads")

            return resubmitted(found, operation, user, content=content, deadline=deadline, envelope=envelope, wnd=wnd, insert=insert, old=old, old_vence=old_vence, stages=stages)

        return _stage_and_receive(operation, content, deadline, connection, envelope, wnd, old, old_vence, receiving, stages)


def _stage_and_receive(operation: Operation, content: bytes, deadline: float, connection, envelope: dict, wnd: Windows, old, old_vence, seat=None, stages: Stages | None = None) -> dict:
    stages = stages or Stages()

    try:
        storage.stage(operation, content, deadline, connection)
    except Exception as error:  # noqa: BLE001 - nada quedo recibido: la misma clave retoma la operacion y vuelve a subir
        journal.release(operation, "STORAGE")
        raise ops._storage_unavailable(error, ops.MSG_STORAGE) from None

    stages.mark("stage")
    envelope = {**envelope, "ventana_hasta": _clock() + wnd.retry}

    try:
        if old is not None:
            journal.receive_superseding(operation, _dump(envelope), old, old_vence)
        else:
            journal.receive(operation, _dump(envelope), wnd.vigencia, seat)
    except journal.SupersedeRejected:
        ops._abort(operation, "SUPERSEDE_REJECTED", published=False)
        raise _rejection(409, "IMAGE_REPLACE_UNAVAILABLE", MSG_REPLACE_UNAVAILABLE) from None
    except (journal.FenceLost, journal.Unconfirmed, journal.QueueBusy):
        journal.release(operation, "UNCONFIRMED")
        raise ops._unknown() from None

    stages.mark("mark")
    spawn_finish(operation, envelope)

    if old is not None:
        _spawn_cleanup(old.operacion_id)                   # la sustitucion ya la invalido: retirar su temporal no hace esperar a la persona

    return {"state": "received", "key": envelope["clave"]}


def _spawn_cleanup(identifier: str) -> None:
    _spawn(lambda: _clean_superseded(identifier))


def _clean_superseded(identifier: str) -> None:
    """Retira el temporal de una sustituida. La sustitucion ya la invalido (ABORTING, `fence` nuevo, sin `datos`), asi que esto solo limpia y se puede repetir: el turno lo da `take_over`, a una sola
    ejecucion. Nunca toca el archivo final. Si falla o el proceso muere, la retoman el arranque (`discover`) o el barrido."""

    try:
        found = journal.get(identifier)

        if found is not None and found.estado == journal.ABORTING and found.error_code == journal.SUPERSEDED:
            ops.recover(found)
    except Exception as error:  # noqa: BLE001
        logger.warning("image_deferred_supersede_cleanup_pending error=%s", type(error).__name__)


def resubmitted(found: Operation, operation: Operation, user: dict, content: bytes | None = None, deadline: float | None = None, envelope: dict | None = None, wnd: Windows | None = None,
                insert=None, old=None, old_vence=None, stages: Stages | None = None) -> dict:
    """La misma clave llega otra vez. Datos distintos: conflicto. Segun el estado: repite el resultado, continua la recepcion, reanuda o consulta."""

    if found.huella != operation.huella:
        raise ops.Rejection(422, "IDEMPOTENCY_KEY_REUSED", "Esta clave ya se usó con otros datos.")

    if found.estado in journal.CONFIRMED:
        return {"state": "succeeded", "registro_id": found.registro_id, "replayed": True}

    wnd = wnd or windows()

    if found.estado == journal.RECEIVED:
        return _resume_or_poke(found, wnd, user)

    if found.estado != journal.RESERVED:
        raise ops._closed()

    taken = ops._take_over(found, sha256=operation.sha256) if found.lease_vencida else None

    if taken is None or content is None:
        return {"state": "in_progress"}

    try:
        insert.get()
    except HTTPException:
        ops._abort(taken, "REJECTED", published=False)
        raise

    return _stage_and_receive(taken, content, deadline, None, envelope, wnd, old, old_vence, stages=stages)       # un reintento tambien sustituye a la anterior


# --- reanudar y consultar ----------------------------------------------------------------------------------------------------------------------


def _resume_or_poke(found: Operation, wnd: Windows, user: dict, explicit: bool = True) -> dict:
    """Una RECEIVED vuelve a pedirse. Con dueno vivo, nada que hacer. Sin dueno: si espera a la persona, se REANUDA (nueva ventana, sin ampliar la vigencia); si no, se retoma sola."""

    if not found.lease_vencida or found.operacion_id in _active:
        return {"state": "received"}

    received = journal.load_received(found.operacion_id)

    if received is None:
        raise ops._closed()

    if received.vencida:
        expire(found)
        raise _rejection(410, "IMAGE_OPERATION_EXPIRED", MESSAGES["EXPIRED"])

    data = _parse(received.datos)

    if data is None:
        cancel(found, "PHOTO_MISSING")
        raise _rejection(410, "IMAGE_OPERATION_LOST", MESSAGES["PHOTO_MISSING"])

    waiting = found.error_code in RECOVERABLE

    if waiting:
        if not explicit:
            return {"state": "received"}

        if data["reanudaciones"] >= MAX_RESUMES:
            raise _rejection(429, "IMAGE_RESUME_LIMIT", MSG_RESUME_LIMIT)

        if _clock() - data["ultima_reanudacion"] < wnd.gap:
            raise _rejection(429, "IMAGE_RESUME_TOO_SOON", MSG_RESUME_SOON, retryable=True)

        data = {**data, "reanudaciones": data["reanudaciones"] + 1, "ultima_reanudacion": _clock(), "ventana_hasta": _clock() + wnd.retry}

    taken = ops._take_over(found)

    if taken is None:                                             # otra ejecucion se adelanto: reanudaciones simultaneas, una sola gana
        return {"state": "received"}

    if waiting and not journal.save_data(taken, _dump(data)):
        return {"state": "received"}

    spawn_finish(taken, data)

    return {"state": "received"}


def resume(user: dict, catalog_id: str, raw_key: str) -> dict:
    """Reanudacion explicita de un envio que espera a la persona. Permisos ACTUALES. Solo el autor."""

    key, _ = record_idempotency.parse_key(raw_key, allow_expired=True)
    found = journal.get(_identifier(catalog_id, user["usuario_id"], key))

    if found is None or found.estado != journal.RECEIVED:
        raise ops._closed() if found is not None else _rejection(404, "IMAGE_OPERATION_NOT_FOUND", MSG_NOT_RECOVERABLE)

    return {"operation": _resume_or_poke(found, windows(), user)}


def status(catalog_id: str, user: dict, raw_key: str) -> dict:
    """Estado de UN alta del PROPIO usuario. Lee BigQuery salvo que este mismo proceso la este terminando. Una RECEIVED sin dueno que no espera a la persona se retoma."""

    key, _ = record_idempotency.parse_key(raw_key, allow_expired=True)
    identifier = _identifier(catalog_id, user["usuario_id"], key)

    if identifier in _active:
        return {"operation": {"state": "received"}}

    found = journal.get(identifier)

    if found is None:
        return {"operation": {"state": "not_found"}}

    return _view(found, poke=True)


def _view(found: Operation, poke: bool = False) -> dict:
    if found.estado in journal.CONFIRMED:
        return {"operation": {"state": "succeeded"}, "registro_id": found.registro_id}

    if found.estado == journal.RESERVED:
        return {"operation": {"state": "incomplete" if found.lease_vencida else "in_progress"}}

    if found.estado == journal.RECEIVED:
        if found.lease_vencida and poke and finishes():
            try:
                _resume_or_poke(found, windows(), {}, explicit=False)
            except HTTPException:
                return _view(journal.get(found.operacion_id) or found)

        if found.lease_vencida and found.error_code in RECOVERABLE:
            return {"operation": {"state": "retryable", "action": RECOVERABLE[found.error_code], "code": found.error_code, "message": MESSAGES[found.error_code], "recover": True}}

        return {"operation": {"state": "received"}}

    if found.error_code in DEFINITIVE:
        return {"operation": {"state": "failed", "code": found.error_code, "message": MESSAGES[found.error_code]}}

    return {"operation": {"state": "closed"}}


def list_pending(user: dict, catalog_id: str) -> dict:
    """Los envios recibidos de ESTA persona en ESTE catalogo, para recuperarlos desde otro dispositivo. Solo con el guardado diferido encendido."""

    if mode() != "on" or not finishes():
        return {"operations": []}

    items = []

    for pending in journal.user_received(user["usuario_id"], catalog_id):
        data = _parse(pending.datos)

        if data is None or pending.vencida:
            continue

        view = _view(pending.operation)["operation"]
        items.append({"key": data["clave"], **{k: v for k, v in view.items() if k != "message"}, **({"message": view["message"]} if "message" in view else {})})

    return {"operations": items}


def recoverable_data(user: dict, catalog_id: str, raw_key: str) -> dict:
    """Los datos que la persona capturo, para volver a mostrarlos en el formulario. Solo el autor, con permisos ACTUALES, un envio que espera correccion o reanudacion y dentro de la vigencia."""

    found, data = _recoverable(user, catalog_id, raw_key)
    values = {name: value for name, value in data["valores"].items() if name != found.campo}

    return {"values": values, "photo": {"filename": found.archivo, "size": data["tamano"], "extension": data["extension"]}, "operation": _view(found)["operation"]}


def recoverable_photo(user: dict, catalog_id: str, raw_key: str) -> tuple[bytes, str]:
    found, data = _recoverable(user, catalog_id, raw_key)

    try:
        return storage.read_staged(found), data["extension"]
    except storage.StagedMissing:
        cancel(found, "PHOTO_MISSING")
        raise _rejection(410, "IMAGE_OPERATION_LOST", MESSAGES["PHOTO_MISSING"]) from None
    except Exception as error:  # noqa: BLE001
        raise ops._storage_unavailable(error, ops.MSG_STORAGE) from None


def _recoverable(user: dict, catalog_id: str, raw_key: str) -> tuple[Operation, dict]:
    key, _ = record_idempotency.parse_key(raw_key, allow_expired=True)
    identifier = _identifier(catalog_id, user["usuario_id"], key)

    try:
        authorize_fresh(user["usuario_id"], catalog_id)
    except HTTPException:
        cancel_for_revoked(identifier, user["usuario_id"])
        raise

    found = journal.get(identifier)

    if found is None or found.estado != journal.RECEIVED or not found.lease_vencida or found.error_code not in RECOVERABLE:
        raise _rejection(409, "IMAGE_OPERATION_NOT_RECOVERABLE", MSG_NOT_RECOVERABLE)

    received = journal.load_received(identifier)

    if received is None or received.vencida:
        expire(found)
        raise _rejection(410, "IMAGE_OPERATION_EXPIRED", MESSAGES["EXPIRED"])

    data = _parse(received.datos)

    if data is None:
        cancel(found, "PHOTO_MISSING")
        raise _rejection(410, "IMAGE_OPERATION_LOST", MESSAGES["PHOTO_MISSING"])

    return found, data


# --- cancelaciones -----------------------------------------------------------------------------------------------------------------------------


def cancel(operation: Operation, code: str) -> bool:
    """Cancelacion DEFINITIVA: sube el `fence`, vacia `datos` y retira la foto temporal a la papelera. True si esta ejecucion la cancelo."""

    return _cancel(operation.operacion_id, code)


def _cancel(identifier: str, code: str, usuario_id: str | None = None, only_expired: bool = False) -> bool:
    try:
        if not journal.cancel_unowned(identifier, code, usuario_id, only_expired):
            return False

        owned = journal.get(identifier)
        taken = journal.take_over(owned, to_state=journal.ABORTING) if owned is not None and owned.estado == journal.ABORTING else None

        if taken is not None:
            ops._undo(taken, published=True)
            journal.move(taken, journal.ABORTED, code)
    except Exception as error:  # noqa: BLE001 - lo que no se pudo retirar lo termina la limpieza
        logger.warning("image_deferred_cancel_pending error=%s", type(error).__name__)

    return True


def expire(operation: Operation) -> bool:
    return _cancel(operation.operacion_id, "EXPIRED", only_expired=True)


def cancel_for_revoked(identifier: str, usuario_id: str) -> None:
    """La persona ya no tiene permiso y vuelve a tocar su envio: se cancela y se elimina su dato."""

    _cancel(identifier, "PERMISSION_REVOKED", usuario_id)


# --- terminacion ---------------------------------------------------------------------------------------------------------------------------------

_active: dict[str, float] = {}
_active_lock = threading.Lock()
_slots = threading.BoundedSemaphore(FINISH_SLOTS)
_started_chain = {"timer": None, "count": 0}


def _spawn(function) -> None:
    threading.Thread(target=function, name="e32-finish", daemon=True).start()


def spawn_finish(operation: Operation, envelope: dict | None = None) -> None:
    """Termina la operacion en segundo plano. Quien la recibio no espera. Una sola terminacion por operacion y proceso."""

    with _active_lock:
        if operation.operacion_id in _active:
            return

        _active[operation.operacion_id] = time.monotonic()

    def run():
        seat = journal.expect_confirmation()             # las terminaciones de un lote se agrupan en una transaccion

        try:
            with _slots:
                _drive(operation, envelope, seat)
        except Exception as error:  # noqa: BLE001
            logger.warning("image_deferred_finish_failed error=%s", type(error).__name__)
        finally:
            seat.close()

            with _active_lock:
                _active.pop(operation.operacion_id, None)

    _spawn(run)


class _Outcome(Exception):
    def __init__(self, kind: str, code: str):
        super().__init__(kind, code)
        self.kind, self.code = kind, code


def _drive(operation: Operation, envelope: dict | None, seat) -> str:
    """Intenta terminar; los fallos transitorios se reintentan dentro de la ventana (10 min) y despues la operacion espera a la persona. Devuelve el resultado, sin lanzar."""

    data = envelope

    if data is None:
        received = journal.load_received(operation.operacion_id)

        if received is None:
            return "lost"

        if received.vencida:
            expire(operation)
            return "cancelled:EXPIRED"

        data = _parse(received.datos)

        if data is None:
            cancel(operation, "PHOTO_MISSING")
            return "cancelled:PHOTO_MISSING"

    data = {**data, "ventana_hasta": max(data["ventana_hasta"], _clock() + windows().retry)}      # quien retoma tras un reinicio da a la operacion su propia ventana
    delay = 2.0

    while True:
        try:
            _attempt(operation, data, seat)

            return "committed"
        except _Outcome as outcome:
            kind, code = outcome.kind, outcome.code

            if kind == "cancel":
                cancel(operation, code)
                return f"cancelled:{code}"

            if kind == "lost":
                return "lost"

            if kind == "wait":                                # espera a la persona (corregir o reanudar)
                journal.release(operation, code)
                return f"waiting:{code}"

            # transitorio
            if _clock() + delay >= data["ventana_hasta"]:
                journal.release(operation, "RETRIES_EXHAUSTED")
                return "waiting:RETRIES_EXHAUSTED"

            journal.release(operation, code)
            _sleep(delay + random.uniform(0, 0.5))
            delay = min(delay * 2, 60.0)
            seat = None
            retaken = None

            try:
                retaken = journal.take_over(operation)
            except Exception:  # noqa: BLE001
                retaken = None

            if retaken is None:
                return "lost"

            operation = retaken


def _attempt(operation: Operation, data: dict, seat) -> None:
    """Un intento: permisos actuales, datos, foto y confirmacion. Lanza _Outcome para todo lo que no sea terminar."""

    from app.services.catalog_service import catalog_service

    deadline = time.monotonic() + journal.LEASE_SECONDS - ops.SAFETY_SECONDS
    catalog_id, record_id = operation.catalogo_id, operation.registro_id

    try:
        user, catalog = authorize_fresh(operation.usuario_id, catalog_id)
    except HTTPException as error:
        raise _Outcome("cancel", "CATALOG_UNAVAILABLE" if error.status_code == 404 else ("USER_INACTIVE" if error.detail == "Sin acceso" else "PERMISSION_REVOKED")) from None
    except Exception:  # noqa: BLE001 - BigQuery no respondio: transitorio
        raise _Outcome("retry", "TIMEOUT") from None

    try:
        fields = catalog_service.get_catalog_fields(catalog_id)

        if not ops.compatible(catalog, fields):
            raise _Outcome("cancel", "CATALOG_UNAVAILABLE")

        write = catalog_service.prepare_record_insert(catalog_id, data["valores"], operation.usuario_id, record_id, one_fetch=True)
    except HTTPException as error:
        if error.status_code == 404:
            raise _Outcome("cancel", "CATALOG_UNAVAILABLE") from None

        raise _Outcome("wait", "DATA_INVALID") from None
    except _Outcome:
        raise
    except Exception:  # noqa: BLE001
        raise _Outcome("retry", "TIMEOUT") from None

    if write.get("guarded") is not None:                          # ahora protegido con llaves o referencias
        raise _Outcome("cancel", "CATALOG_UNAVAILABLE")

    try:
        renamed = storage.finalize(operation, deadline, lambda: ops._assert_unreferenced(operation))
    except ops.Rejection as rejection:
        if rejection.code == "IMAGE_NAME_BUSY":
            raise _Outcome("wait", "NAME_BUSY") from None

        raise _Outcome("wait", "NAME_CONFLICT") from None
    except storage.NameTaken:
        raise _Outcome("wait", "NAME_CONFLICT") from None
    except storage.StagedMissing:
        raise _Outcome("cancel", "PHOTO_MISSING") from None
    except storage.LeaseExpired:
        raise _Outcome("retry", "TIMEOUT") from None
    except Exception:  # noqa: BLE001
        raise _Outcome("retry", "STORAGE") from None

    row, audit = ops._audit_insert(user, AuditAction.CREATE_RECORD, operation, metadata={"with_image": True, "deferred": True, "extension": data["extension"], "size_bytes": data["tamano"]})

    try:
        journal.confirm(journal.Commit(operation, write, audit, deferred=True), seat)
        operation.estado = journal.COMMITTED
    except journal.FenceLost:
        _after_fence_lost(operation, renamed)
    except (journal.Unconfirmed, journal.QueueBusy):
        raise _Outcome("retry", "UNCONFIRMED") from None
    except Exception:  # noqa: BLE001
        raise _Outcome("retry", "UNCONFIRMED") from None

    emit_archive(row)


def _after_fence_lost(operation: Operation, renamed: bool = False) -> None:
    """La confirmacion no escribio nada: se lee por que. Confirmada por otra ejecucion = hecho; vencida = se cancela; otra cosa = otra ejecucion la tiene."""

    try:
        current = journal.get(operation.operacion_id)
    except Exception:  # noqa: BLE001
        raise _Outcome("retry", "UNCONFIRMED") from None

    if current is not None and current.estado in journal.CONFIRMED:
        return

    if current is not None and current.estado == journal.RECEIVED:
        received = journal.load_received(operation.operacion_id)

        if received is not None and received.vencida:
            raise _Outcome("cancel", "EXPIRED")

    if renamed and current is not None and current.error_code == journal.SUPERSEDED:
        # La sustituyeron mientras esta ejecucion le daba el nombre final: solo ella sabe que ese archivo es suyo, y lo retira (a la papelera, si nadie lo usa).
        try:
            ops._undo(operation)
        except Exception as error:  # noqa: BLE001
            logger.warning("image_deferred_supersede_withdraw_failed error=%s", type(error).__name__)

    raise _Outcome("lost", "FENCE")


# --- descubrimiento tras un reinicio ------------------------------------------------------------------------------------------------------------


def discover(limit: int = DISCOVER_LIMIT, chain: int = 0) -> dict:
    """UNA lectura de las recibidas sin terminar: las vencidas se cancelan, las sin dueno se retoman y, si alguna tiene dueno vivo, se programa UN aviso para cuando venza su plazo. En regimen
    estable no se ejecuta nunca: solo al arrancar y cuando el barrido oportunista de las operaciones lo pide. No se repite mas de MAX_DISCOVER_CHAIN veces seguidas."""

    summary = {"expired": 0, "resumed": 0, "waiting": 0, "owned": 0}

    if not finishes():
        return summary

    started = time.perf_counter()

    try:
        pending = journal.pending_received(limit)
    except Exception as error:  # noqa: BLE001 - sin migrar o BigQuery no disponible: no hay nada que descubrir
        logger.warning("image_deferred_discover_unavailable error=%s", type(error).__name__)
        return summary

    soonest = None

    for item in pending:
        operation = item.operation

        replaced = operation.estado == journal.ABORTING              # sustituida con la limpieza pendiente

        if item.vencida and not replaced:
            summary["expired"] += expire(operation)
        elif item.lease_en > 0:
            summary["owned"] += 1
            soonest = item.lease_en if soonest is None else min(soonest, item.lease_en)
        elif replaced:
            _spawn_cleanup(operation.operacion_id)
            summary["superseded"] = summary.get("superseded", 0) + 1
        elif operation.error_code in RECOVERABLE:
            summary["waiting"] += 1                                    # espera a la persona
        else:
            data = _parse(item.datos)
            taken = ops._take_over(operation)

            if taken is not None:
                spawn_finish(taken, data)
                summary["resumed"] += 1

    if soonest is not None and chain < MAX_DISCOVER_CHAIN:
        _schedule(soonest + 5, chain + 1)

    logger.info("image_deferred_discover uptime_s=%.1f total_ms=%.0f %s", time.monotonic() - _loaded, (time.perf_counter() - started) * 1000, " ".join(f"{k}={int(v)}" for k, v in summary.items()))

    return summary


def _schedule(seconds: float, chain: int) -> None:
    with _active_lock:
        if _started_chain["timer"] is not None:
            return

        timer = threading.Timer(seconds, lambda: _fire(chain))
        timer.daemon = True
        _started_chain["timer"] = timer

    timer.start()


def _fire(chain: int) -> None:
    with _active_lock:
        _started_chain["timer"] = None

    try:
        discover(chain=chain)
    except Exception as error:  # noqa: BLE001
        logger.warning("image_deferred_discover_failed error=%s", type(error).__name__)


def start() -> None:
    """Al arrancar: UNA pasada para terminar o cancelar lo recibido antes de un reinicio, con un retraso al azar para que varias instancias no choquen. Apagada, no hace nada."""

    if not finishes():
        return

    def run():
        _sleep(random.uniform(*STARTUP_JITTER_SECONDS))
        _fire(0)

    threading.Thread(target=run, name="e32-discover", daemon=True).start()
