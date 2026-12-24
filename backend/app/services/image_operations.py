"""E3: alta con fotografia en una sola operacion, y reemplazo y renombrado recuperables. APAGADO por defecto: IMAGE_OPERATIONS=off|drain|on (se lee al arrancar).

  off    todo funciona como siempre; no se lee ni se escribe el registro de operaciones;
  drain  no nacen operaciones; las existentes se consultan, se retoman con su clave, se limpian y siguen protegiendo sus nombres de archivo;
  on     activa en los catalogos compatibles.

Compatible (primera version): catalogo no historico, en el MISMO proyecto de BigQuery que la metadata, con UN solo campo IMAGEN activo, imagenes permitidas y campo que las nombra (D3). Los demas
conservan el flujo de siempre y no pueden hacer obligatoria la foto (D8).

Orden de un alta: validar todo -> comprobar que no hay un archivo con ese nombre -> RESERVAR -> publicar la foto -> CONFIRMAR (registro + auditoria + fin de la operacion en una transaccion).
Que ningun OTRO registro use el nombre se consulta a la vez que se reserva, y es obligatorio antes de dar a la foto su nombre final (E3.1). Un fallo deja la operacion anotada: la misma clave la
retoma, o la limpieza la deshace. E2 (record_idempotency) no interviene ni cambia; de el solo se usa el formato de la clave.
"""

import hashlib
import json
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

from app.config import settings
from app.services import catalog_vigencia, image_journal as journal, image_operation_storage as storage, record_idempotency, reference_rejection_audit
from app.services import reference_keys as rk
from app.services.audit_service import AuditAction, audit_service
from app.services.catalog_folders import images_folder
from app.services.ftp_service import OrgFolder, UnsafeFtpFilename, UnsafeFtpValue, ftp_service, safe_filename
from app.services.image_journal import Operation
from app.utils import parallel
from app.utils.audit_archive import emit_archive

logger = logging.getLogger("app.image_operations")

MODES = ("off", "drain", "on")
_warned = {"invalid_mode": False}

# Margen para que un paso de almacenamiento que empezo a tiempo termine antes de que venza el plazo en BigQuery.
SAFETY_SECONDS = 60
# La persona puede estar reintentando: la limpieza no toca un alta o un reemplazo hasta pasado este tiempo desde que vencio su plazo.
GRACE_SECONDS = 15 * 60
SWEEP_EVERY_SECONDS = 10 * 60
SWEEP_LIMIT = 5

# Hilos propios para abrir el FTPS y validar el alta: las dos cosas tardan, y la validacion lanza a su vez lecturas en el pool de `parallel`, que no admite tareas anidadas.
_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="e3-create")

MSG_CREATED = "Registro creado correctamente"
MSG_NAME_CONFLICT = "Ya existe una foto con ese nombre que no pertenece a este registro. Comprueba si el registro ya se guardó o cambia el dato que nombra la foto."
MSG_NAME_BUSY = "Otra captura en curso está usando ese nombre de foto. Espera un momento y vuelve a intentarlo."
MSG_STORAGE = "No se pudo guardar la foto, así que el registro no se creó. Vuelve a intentarlo."
MSG_STORAGE_REPLACE = "No se pudo guardar la foto. El registro conserva la anterior. Vuelve a intentarlo."
MSG_STORAGE_RENAME = "No se pudo preparar el cambio de nombre de la foto. No se guardó nada. Vuelve a intentarlo."
MSG_UNKNOWN = "No pudimos confirmar el resultado. Vuelve a intentarlo: no se duplicará."
MSG_CLOSED = "Este envío se canceló sin guardar el registro. Vuelve a enviarlo."
MSG_DRAINING = "El alta con foto está en pausa. Inténtalo más tarde."
MSG_NOT_COMPATIBLE = "Este catálogo no admite crear el registro junto con su foto."
MSG_NAME_EMPTY = "Captura el dato que nombra la foto antes de guardarla."
MSG_REQUIRES_UPLOAD = "La foto de este catálogo es obligatoria: el registro debe guardarse junto con su foto."
MSG_RECORD_CHANGED = "El registro cambió mientras se guardaba la foto. Actualiza la página e inténtalo de nuevo."
MSG_IMPORT_REQUIRED = (
    "No se puede importar en este catálogo porque la foto es obligatoria y un archivo no puede incluirla. Captura los registros con su foto desde el formulario. No se importó ningún registro."
)


class Rejection(HTTPException):
    def __init__(self, status: int, code: str, message: str, retryable: bool = False):
        super().__init__(status_code=status, detail={"code": code, "message": message, "retryable": retryable}, headers={"Retry-After": "3"} if retryable else None)
        self.code = code


def _conflict(busy: bool = False) -> Rejection:
    return Rejection(409, "IMAGE_NAME_BUSY", MSG_NAME_BUSY, retryable=True) if busy else Rejection(409, "IMAGE_NAME_CONFLICT", MSG_NAME_CONFLICT)


def _unknown() -> Rejection:
    return Rejection(503, "IMAGE_OPERATION_UNKNOWN", MSG_UNKNOWN, retryable=True)


def _closed() -> Rejection:
    return Rejection(409, "IMAGE_OPERATION_CLOSED", MSG_CLOSED)


def _storage_unavailable(error: Exception, message: str) -> Rejection:
    logger.warning("image_operation_storage_failed error=%s", type(error).__name__)          # sin ruta ni respuesta del servidor

    return Rejection(503, "STORAGE_UNAVAILABLE", message, retryable=True)


# --- interruptor y compatibilidad ----------------------------------------------------------------------------------------------------


def mode() -> str:
    raw = getattr(settings, "image_operations", "off")
    value = raw.strip().lower() if isinstance(raw, str) else ""

    if value in MODES:
        return value

    if raw not in (None, "") and not _warned["invalid_mode"]:
        _warned["invalid_mode"] = True
        logger.warning("image_operations_invalid_mode: se usa off")           # sin el valor recibido

    return "off"


def enabled() -> bool:
    return mode() == "on"


def honors() -> bool:
    """El registro de operaciones existe y sus nombres reservados se respetan."""

    return mode() in ("drain", "on")


def log_startup_mode() -> None:
    logger.info("image_operations_startup mode=%s", mode())


def image_fields(fields) -> list[dict]:
    return [field for field in fields if str(field.get("tipo") or "").upper() == "IMAGEN" and field.get("activo", True)]


def supports(catalog: dict) -> bool:
    """Condiciones del catalogo, sin mirar sus campos ni el interruptor."""

    return (
        not catalog_vigencia.is_historic(catalog)
        and catalog.get("proyecto_bigquery") == settings.google_cloud_project
        and bool(catalog.get("permite_imagenes"))
        and bool(str(catalog.get("campo_nombre_imagen") or "").strip())
    )


def compatible(catalog: dict, fields) -> bool:
    return supports(catalog) and len(image_fields(fields)) == 1


def available(catalog: dict, fields) -> bool:
    """Se anuncia y se usa: encendida y compatible."""

    return enabled() and compatible(catalog, fields)


def required_image(fields) -> bool:
    return any(field.get("obligatorio") for field in image_fields(fields))


def assert_importable(fields) -> None:
    """D4: con la foto obligatoria se rechaza el archivo completo, con E3 encendida o no."""

    if required_image(fields):
        raise HTTPException(status_code=400, detail=MSG_IMPORT_REQUIRED)


def assert_created_with_image(catalog: dict, fields, data: dict) -> None:
    """Con E3 activa, el alta sin archivo de un catalogo con foto obligatoria no puede declarar un nombre de foto que nadie subio."""

    if available(catalog, fields) and required_image(fields) and any(data.get(field["nombre_campo"]) for field in image_fields(fields)):
        raise Rejection(400, "IMAGE_REQUIRES_UPLOAD", MSG_REQUIRES_UPLOAD)


def name_reserved(folder: OrgFolder, filename: str) -> bool:
    return honors() and journal.holder(folder.path, filename) is not None


def assert_name_not_reserved(folder: OrgFolder, filename: str) -> None:
    """Los caminos de siempre (catalogos con varias imagenes, o drain) tampoco escriben sobre el nombre de una operacion sin terminar."""

    if name_reserved(folder, filename):
        raise _conflict(busy=True)


# --- piezas comunes --------------------------------------------------------------------------------------------------------------------


def _referenced(operation: Operation, filename: str) -> bool:
    """¿Algun OTRO registro de los catalogos que comparten la carpeta usa el archivo? Ante la duda lanza: no se toca nada."""

    from app.services.image_cleanup_service import image_cleanup_service

    return image_cleanup_service.referenced_elsewhere({
        "organizacion_id": operation.organizacion_id, "catalogo_id": operation.catalogo_id, "registro_id": operation.registro_id, "carpeta": operation.carpeta, "archivo": filename,
    })


def _assert_unreferenced(operation: Operation) -> None:
    if _referenced(operation, operation.archivo):
        raise _conflict()


def _assert_name_free(operation: Operation, message: str) -> None:
    try:
        storage.assert_name_free(storage.folder_of(operation), operation.archivo, own=operation.anterior)
    except storage.NameTaken:
        raise _conflict() from None
    except Exception as error:  # noqa: BLE001 - fallo del almacenamiento antes de reservar: no hay nada escrito
        raise _storage_unavailable(error, message) from None


def _open_storage(operation: Operation, opened: list) -> storage.Session:
    """Conexion del alta con la carpeta leida y el nombre libre. Se anota en `opened` para cerrarla pase lo que pase."""

    try:
        remote = storage.open_listed(storage.folder_of(operation))
    except Exception as error:  # noqa: BLE001 - fallo del almacenamiento antes de reservar: no hay nada escrito
        raise _storage_unavailable(error, MSG_STORAGE) from None

    opened.append(remote)

    if remote.find(operation.archivo, remote.listing) is not None:
        raise _conflict()

    return remote


def _stable_id(*parts: str) -> str:
    """Identificador determinista con forma de UUID v4 (no se confunde con los registros de E2, que son v5)."""

    return str(uuid.UUID(bytes=hashlib.sha256("\n".join(("cm-e3-v1", *parts)).encode("utf-8")).digest()[:16], version=4))


def _digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def image_name(catalog: dict, values: dict, extension: str) -> str:
    """Misma regla de nombre que la subida y el renombrado de siempre (ftp_service.image_filename)."""

    wanted = str(catalog["campo_nombre_imagen"]).upper()
    value = next((value for key, value in values.items() if str(key).upper() == wanted), None)

    if value is None or not str(value).strip():
        raise Rejection(400, "IMAGE_NAME_EMPTY", MSG_NAME_EMPTY)

    try:
        return ftp_service.image_filename(value, extension)
    except UnsafeFtpFilename:
        raise HTTPException(status_code=400, detail="El nombre de imagen no es valido") from None


def folder_for(organization: dict, catalog: dict) -> OrgFolder:
    if not (catalog.get("ruta_imagenes") or organization.get("ruta_ftp_base")):
        raise HTTPException(status_code=400, detail="La organizacion no tiene almacenamiento de imagenes configurado")

    try:
        return images_folder(organization, catalog)
    except UnsafeFtpValue:
        raise HTTPException(status_code=400, detail="Ruta de imagen no permitida") from None


def _record(operation: Operation) -> dict | None:
    from app.services.catalog_service import catalog_service

    try:
        return catalog_service.get_record(catalog_id=operation.catalogo_id, registro_id=operation.registro_id)
    except HTTPException as error:
        if error.status_code == 404:
            return None

        raise


def _undo(operation: Operation, published: bool = True) -> None:
    if operation.tipo == journal.RENAME:
        storage.undo_rename(operation)

        if _record(operation) is None:
            storage.retire_orphan(operation, lambda: _referenced(operation, operation.anterior))
    else:
        storage.undo(operation, lambda: _referenced(operation, operation.archivo), published)


def _abort(operation: Operation, error_code: str, published: bool = True) -> None:
    """Rechazo definitivo: la operacion ya no puede confirmar y se retira lo suyo. Si algo falla, queda para la limpieza."""

    try:
        if journal.move(operation, journal.ABORTING, error_code):
            _undo(operation, published)
            journal.move(operation, journal.ABORTED, error_code)
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_abort_pending error=%s", type(error).__name__)


def _reserve(operation: Operation, seat: journal.Seat | None = None) -> journal.Reservation:
    try:
        reservation = journal.reserve(operation, seat)

        if reservation.kind == "name_taken" and _recover_holder(reservation.operation):
            reservation = journal.reserve(operation)

        return reservation
    except (journal.QueueBusy, journal.Unconfirmed):
        raise _unknown() from None


def _recover_holder(holder: Operation) -> bool:
    """El nombre lo tiene una operacion abandonada hace tiempo: se limpia ahora."""

    return any(item.operacion_id == holder.operacion_id for item in journal.abandoned(SWEEP_LIMIT, GRACE_SECONDS)) and recover(holder) in ("undone", "completed")


def _take_over(operation: Operation, **kwargs) -> Operation | None:
    try:
        return journal.take_over(operation, **kwargs)
    except journal.QueueBusy:
        raise _unknown() from None


def _publish(operation: Operation, content: bytes, deadline: float, message: str, opened: storage.Session | None = None, before_final=None) -> None:
    try:
        storage.publish(operation, content, deadline, opened, before_final)
    except Rejection as rejection:                           # de `before_final`: el nombre es de otro registro
        _abort(operation, rejection.code, published=False)
        raise
    except storage.NameTaken:
        _abort(operation, "NAME_TAKEN", published=False)
        raise _conflict() from None
    except Exception as error:  # noqa: BLE001
        journal.release(operation, "STORAGE")
        raise _storage_unavailable(error, message) from None


def _confirm(operation: Operation, commit: journal.Commit, seat: journal.Seat | None = None) -> None:
    try:
        journal.confirm(commit, seat)
        operation.estado = commit.state
    except journal.RecordChanged:
        _abort(operation, "RECORD_CHANGED")
        raise HTTPException(status_code=409, detail=MSG_RECORD_CHANGED) from None
    except (journal.FenceLost, journal.Unconfirmed, journal.QueueBusy):
        journal.release(operation, "UNCONFIRMED")
        raise _unknown() from None
    except rk.ReferenceKeyRejection as rejection:
        if rejection.code == rk.CATALOG_BUSY:
            journal.release(operation, "CATALOG_BUSY")
        else:
            _abort(operation, "REJECTED")

        raise
    except Exception:
        journal.release(operation, "CONFIRM")
        raise


def _audit_insert(user: dict, action: AuditAction, operation: Operation, **details) -> tuple[dict, dict]:
    """El evento se escribe en la MISMA transaccion que el registro: ni falta ni se repite."""

    row = audit_service.build_row(user, action, organization_id=operation.organizacion_id, catalog_id=operation.catalogo_id, record_id=operation.registro_id, **details)

    return row, audit_service.insert_parts(row)


# --- alta con foto ------------------------------------------------------------------------------------------------------------------------


def create(catalog: dict, fields, data: dict, upload_digest: str, content: bytes, extension: str, user: dict, raw_key: str) -> dict:
    """Crea el registro con su foto, o no crea nada. Devuelve {"state": "succeeded"|"in_progress", "registro_id", "replayed"}. Quien llama ya autorizo y proceso la imagen."""

    from app.services.catalog_service import catalog_service

    deadline = time.monotonic() + journal.LEASE_SECONDS - SAFETY_SECONDS
    key, _ = record_idempotency.parse_key(raw_key)
    catalog_id, actor = catalog["catalogo_id"], user["usuario_id"]
    field = image_fields(fields)[0]["nombre_campo"]
    filename = image_name(catalog, data, extension)
    data = {**data, field: filename}
    identifier = _stable_id("operacion", catalog_id, actor, key)
    record_id = _stable_id("registro", identifier)

    # Lo que solo lee va a la vez. Ninguna tarea ni conexion queda suelta al salir.
    opened: list = []
    tasks = [parallel.submit(journal.get, identifier), parallel.submit(catalog_service.prepare_record_insert, catalog_id, data, actor, record_id, one_fetch=True, executor=_pool)]

    try:
        folder = folder_for(catalog_service.get_organization(catalog["organizacion_id"]), catalog)
        operation = Operation(
            identifier, journal.CREATE, catalog["organizacion_id"], catalog_id, actor, record_id, _digest(data, upload_digest), folder.root, folder.path, field, filename,
            sha256=storage.digest(content), bytes=len(content),
        )
        tasks += [parallel.submit(_open_storage, operation, opened, executor=_pool), parallel.submit(_assert_unreferenced, operation)]

        return _create(operation, *tasks, content, extension, deadline, user)
    finally:
        for pending in tasks:
            pending.wait()                                 # su resultado ya no importa

        for connection in opened:
            connection.close()


def _create(operation: Operation, existing, insert, remote, unreferenced, content: bytes, extension: str, deadline: float, user: dict) -> dict:
    """`existing`, `insert`, `remote` y `unreferenced`: lecturas en marcha. Un rechazo de las validaciones solo cuenta si la operacion es nueva o se retoma."""

    connection = None

    with journal.expect_reservation() as seat:
        found = existing.get()

        if found is None:
            if not enabled():
                raise Rejection(503, "IMAGE_OPERATIONS_DRAINING", MSG_DRAINING)

            insert.get()
            connection = remote.get()

            if unreferenced.ready():                       # si ya se sabe que el nombre es de otro registro, no se reserva
                unreferenced.get()

            reservation = _reserve(operation, seat)

            if reservation.kind == "name_taken":
                raise _conflict(busy=True)

            found = reservation.operation if reservation.kind == "existing" else None

    with journal.expect_confirmation() as seat:
        if found is not None:
            if found.huella != operation.huella:
                raise Rejection(422, "IDEMPOTENCY_KEY_REUSED", "Esta clave ya se usó con otros datos.")

            if found.estado in journal.CONFIRMED:
                return {"state": "succeeded", "registro_id": found.registro_id, "replayed": True}

            if found.estado != journal.RESERVED:
                raise _closed()

            taken = _take_over(found, sha256=operation.sha256) if found.lease_vencida else None

            if taken is None:
                return {"state": "in_progress"}

            operation, connection = taken, None            # pudo publicar antes: se mira la carpeta de nuevo

            try:
                insert.get()
            except HTTPException:
                _abort(operation, "REJECTED")
                raise

        _publish(operation, content, deadline, MSG_STORAGE, connection, unreferenced.get)
        row, audit = _audit_insert(user, AuditAction.CREATE_RECORD, operation, metadata={"with_image": True, "extension": extension, "size_bytes": len(content)})
        _confirm(operation, journal.Commit(operation, insert.get(), audit), seat)

    emit_archive(row)

    return {"state": "succeeded", "registro_id": operation.registro_id, "replayed": False}


def status(catalog_id: str, user: dict, raw_key: str) -> dict:
    """Estado de UN alta del propio usuario. Solo lee."""

    key, _ = record_idempotency.parse_key(raw_key, allow_expired=True)
    found = journal.get(_stable_id("operacion", catalog_id, user["usuario_id"], key))

    if found is None:
        return {"operation": {"state": "not_found"}}

    if found.estado in journal.CONFIRMED:
        return {"operation": {"state": "succeeded"}, "registro_id": found.registro_id}

    if found.estado != journal.RESERVED:
        return {"operation": {"state": "closed"}}

    return {"operation": {"state": "incomplete" if found.lease_vencida else "in_progress"}}


# --- reemplazo (y primera foto de un registro existente) -----------------------------------------------------------------------------------------


def replace(catalog: dict, organization: dict, record: dict, registro_id: str, field: str, filename: str, content: bytes, extension: str, user: dict) -> None:
    """Sube la foto de un registro que ya existe. La anterior va a la papelera; nunca se pierde ni queda suelta."""

    from app.services.catalog_service import catalog_service

    deadline = time.monotonic() + journal.LEASE_SECONDS - SAFETY_SECONDS
    folder = folder_for(organization, catalog)
    current = str(record.get(field) or "")

    try:
        previous = safe_filename(current) if current else None
    except UnsafeFtpFilename:
        previous = None                                # valor guardado que no es un archivo: no hay nada que retirar

    sha = storage.digest(content)
    operation = Operation(
        str(uuid.uuid4()), journal.REPLACE, catalog["organizacion_id"], catalog["catalogo_id"], user["usuario_id"], registro_id, _digest(registro_id, field, filename, current, sha),
        folder.root, folder.path, field, filename, anterior=previous, sha256=sha, bytes=len(content),
    )
    write = catalog_service.prepare_image_update(catalog["catalogo_id"], registro_id, field, filename, user["usuario_id"], current)
    reservation = _reserve_replacement(operation)

    if reservation.kind != "new":
        holder = reservation.operation
        # I3: el intento anterior de esta misma subida se quedo a medias: se retoma en lugar de responder que el nombre esta ocupado.
        taken = _take_over(holder) if holder.huella == operation.huella and holder.estado == journal.RESERVED and holder.lease_vencida else None

        if taken is None:
            raise _conflict(busy=True)

        operation = taken

    _publish(operation, content, deadline, MSG_STORAGE_REPLACE)
    retires = operation.anterior is not None and operation.anterior.lower() != filename.lower()
    row, audit = _audit_insert(user, AuditAction.UPLOAD_IMAGE, operation, field=field, metadata={"extension": extension, "size_bytes": len(content), "replaced": bool(current)})
    _confirm(operation, journal.Commit(operation, write, audit, journal.CLEANUP_PENDING if retires else journal.COMMITTED))
    emit_archive(row)

    if retires:
        _finish_replacement(operation)


def _reserve_replacement(operation: Operation) -> journal.Reservation:
    """Un intento anterior de la MISMA subida pudo dejar su archivo publicado: se mira antes de decidir que el nombre es de otro."""

    holder = journal.holder(operation.carpeta, operation.archivo)

    if holder is not None and holder.huella == operation.huella:
        return journal.Reservation("name_taken", holder)

    _assert_name_free(operation, MSG_STORAGE_REPLACE)
    _assert_unreferenced(operation)

    return _reserve(operation)


def _finish_replacement(operation: Operation) -> bool:
    """El reemplazo ya esta confirmado: un fallo aqui solo deja la foto anterior pendiente de retirar."""

    try:
        storage.retire_previous(operation, lambda: _referenced(operation, operation.anterior))

        return journal.move(operation, journal.COMMITTED)
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_cleanup_pending error=%s", type(error).__name__)
        return False


# --- renombrado -----------------------------------------------------------------------------------------------------------------------------------


def begin_rename(catalog: dict, folder: OrgFolder, registro_id: str, field: str, old: str, new: str, user: dict) -> Operation:
    """ANTES de guardar los datos: el nombre nuevo esta libre y queda reservado. Si no, no se guarda nada."""

    operation = Operation(
        str(uuid.uuid4()), journal.RENAME, catalog["organizacion_id"], catalog["catalogo_id"], user["usuario_id"], registro_id, _digest(registro_id, field, old, new),
        folder.root, folder.path, field, new, anterior=old,
    )
    _assert_name_free(operation, MSG_STORAGE_RENAME)
    _assert_unreferenced(operation)

    if _reserve(operation).kind != "new":
        raise _conflict(busy=True)

    return operation


def cancel_rename(operation: Operation) -> None:
    """Los datos no se guardaron: el archivo no se toco."""

    try:
        journal.move(operation, journal.ABORTED, "DATA_NOT_SAVED")
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_abort_pending error=%s", type(error).__name__)


def finish_rename(operation: Operation, user: str) -> str:
    """Los datos YA se guardaron. "completed", "missing" (no habia archivo: el registro conserva el nombre anterior) o "pending" (se completara despues). Nunca lanza."""

    try:
        return _rename(operation, user)
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_rename_pending error=%s", type(error).__name__)
        journal.release(operation, "RENAME")
        return "pending"


def _rename(operation: Operation, user: str) -> str:
    from app.services.catalog_service import catalog_service

    if not storage.rename(operation):
        journal.move(operation, journal.ABORTED, "MISSING")
        return "missing"

    write = catalog_service.prepare_image_update(operation.catalogo_id, operation.registro_id, operation.campo, operation.archivo, user, operation.anterior)

    try:
        journal.confirm(journal.Commit(operation, write))
    except rk.ReferenceKeyRejection as rejection:
        # CL-M3: quien llama (renombrado y limpieza) absorbe el rechazo, no llega a la respuesta HTTP: se audita aqui, con el usuario de la operacion.
        # La operacion sigue reservada y cada barrido la reintenta sin tope: una sola fila por operacion, la registre quien la registre primero.
        reference_rejection_audit.record({"usuario_id": user}, rejection, catalog_id=operation.catalogo_id, organization_id=operation.organizacion_id, once=operation.operacion_id)
        raise

    operation.estado = journal.COMMITTED

    return "completed"


# --- limpieza --------------------------------------------------------------------------------------------------------------------------------------


def _still_wanted(operation: Operation) -> bool:
    """El renombrado se completa solo si el registro sigue con la foto anterior y sus datos siguen pidiendo el nombre nuevo."""

    from app.services.catalog_service import catalog_service

    record = _record(operation)

    if record is None or record.get(operation.campo) != operation.anterior:
        return False

    try:
        return image_name(catalog_service.get_catalog(operation.catalogo_id), record, os.path.splitext(operation.anterior)[1]) == operation.archivo
    except HTTPException:
        return False


def recover(operation: Operation) -> str:
    """Termina o deshace UNA operacion abandonada: "completed", "undone", "failed" (se reintentara) o "skipped" (otra ejecucion la tiene)."""

    renaming = operation.tipo == journal.RENAME and operation.estado == journal.RESERVED
    target = operation.estado if operation.estado == journal.CLEANUP_PENDING or renaming else journal.ABORTING

    try:
        owned = journal.take_over(operation, to_state=target)
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_recover_failed error=%s", type(error).__name__)
        return "failed"

    if owned is None:
        return "skipped"

    try:
        if owned.estado == journal.CLEANUP_PENDING:
            if _finish_replacement(owned):
                return "completed"
        elif renaming and _still_wanted(owned):
            return "completed" if _rename(owned, owned.usuario_id) == "completed" else "undone"
        else:
            if renaming and not journal.move(owned, journal.ABORTING, "NOT_WANTED"):
                return "skipped"

            _undo(owned, published=owned.error_code != journal.SUPERSEDED)

            if journal.move(owned, journal.ABORTED, owned.error_code or "ABANDONED"):
                return "undone"
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_recover_failed error=%s", type(error).__name__)

    exhausted = owned.intentos >= journal.MAX_CLEANUP_ATTEMPTS and owned.estado == journal.ABORTING

    try:
        journal.move(owned, journal.CLEANUP_FAILED if exhausted else owned.estado, journal.SUPERSEDED if owned.error_code == journal.SUPERSEDED else "CLEANUP")     # la marca no se pierde
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_recover_failed error=%s", type(error).__name__)

    return "failed"


def sweep(limit: int = 50, manual: bool = True) -> dict:
    """Termina o deshace las operaciones abandonadas. `manual` incluye las que agotaron sus intentos automaticos. Apagada, no hace nada."""

    summary = {"completed": 0, "undone": 0, "failed": 0, "skipped": 0}

    if honors():
        for operation in journal.abandoned(limit, GRACE_SECONDS, include_failed=manual):
            summary[recover(operation)] += 1

    return summary


_sweep_lock = threading.Lock()
_next_sweep = {"at": 0.0}


def sweep_if_due() -> None:
    """Barrido acotado y oportunista tras una operacion (sin programador): como mucho uno por proceso cada 10 minutos. Nunca lanza."""

    if not honors():
        return

    with _sweep_lock:
        if time.monotonic() < _next_sweep["at"]:
            return

        _next_sweep["at"] = time.monotonic() + SWEEP_EVERY_SECONDS

    try:
        sweep(SWEEP_LIMIT, manual=False)
    except Exception as error:  # noqa: BLE001
        logger.warning("image_operation_sweep_failed error=%s", type(error).__name__)
