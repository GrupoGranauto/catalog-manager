"""E3: efectos en el almacenamiento de una operacion con fotografia. Una conexion por paso (un alta abre una sola: la que comprobo el nombre tambien publica); todo archivo tocado es de la operacion o esta probado que lo es.

Publicar = subir con un nombre temporal que lleva la operacion y su `fence`, comprobar el tamano y renombrar al nombre final (que no debe existir). El cliente nunca ve un archivo a medias.
Deshacer = mandar a la papelera SOLO los temporales de la operacion y el archivo final cuyo contenido es el de la operacion; y devolver a su sitio la foto que se iba a reemplazar.
Nada se borra ni se sobrescribe. Un archivo que no se puede probar como propio no se toca.
"""

import hashlib
import io
import os
import time
import uuid
from contextlib import contextmanager
from ftplib import error_perm

from app.services import ftp_trash
from app.services.ftp_service import OrgFolder, ftp_service, retrieve, safe_filename
from app.services.image_journal import Operation

MAX_READ_BYTES = 10 * 1024 * 1024
REUSE_SECONDS = 20                           # una conexion mas tiempo en espera pudo cerrarla el servidor: se abre otra


class NameTaken(Exception):
    """Ya existe en la carpeta un archivo con ese nombre que no es de la operacion."""


class LeaseExpired(Exception):
    """No queda tiempo seguro para escribir: otra ejecucion podria retomar la operacion."""


class IncompleteUpload(Exception):
    """El archivo recibido no tiene el tamano enviado."""


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def temporary_prefix(operation: Operation) -> str:
    return f"_tmp_{operation.operacion_id.replace('-', '')}_"


def temporary_name(operation: Operation) -> str:
    return safe_filename(f"{temporary_prefix(operation)}f{operation.fence}{os.path.splitext(operation.archivo)[1]}")


def trash_name(operation: Operation, role: str, filename: str) -> str:
    """Nombre en la papelera, siempre el mismo para la misma operacion y papel: repetir el movimiento se reconoce."""

    return ftp_trash.trash_name(str(uuid.uuid5(uuid.UUID(operation.operacion_id), role)), filename)


def folder_of(operation: Operation) -> OrgFolder:
    return OrgFolder(root=operation.raiz, path=operation.carpeta)


class Session:
    """Conexion abierta en la carpeta de la operacion."""

    def __init__(self, ftp, folder: OrgFolder):
        self.ftp, self.folder, self.trash = ftp, folder, ftp_trash.trash_folder(folder)
        self.listing: list[str] | None = None        # contenido de la carpeta al abrirla con `open_listed`
        self.used = time.monotonic()

    def alive(self) -> bool:
        """Sigue sirviendo para publicar. Solo pregunta: si falla, no se escribio nada y se abre otra."""

        if self.ftp is None or time.monotonic() - self.used > REUSE_SECONDS:
            return False

        try:
            self.ftp.voidcmd("NOOP")
        except Exception:  # noqa: BLE001
            return False

        return True

    def close(self) -> None:
        ftp, self.ftp = self.ftp, None

        if ftp is None:
            return

        try:
            ftp.quit()
        except Exception:  # noqa: BLE001
            ftp.close()

    def names(self) -> list[str]:
        self.ftp.cwd(self.folder.path)

        return [name.rsplit("/", 1)[-1] for name in self.ftp.nlst()]

    def find(self, filename: str, names: list[str] | None = None) -> str | None:
        """Nombre real de un archivo que chocaria con `filename` (sin distinguir mayusculas)."""

        wanted = filename.lower()

        return next((name for name in (self.names() if names is None else names) if name.lower() == wanted), None)

    def trash_names(self) -> list[str]:
        self.ftp.cwd(self.folder.root)

        if ftp_trash.TRASH_DIR not in [name.rsplit("/", 1)[-1] for name in self.ftp.nlst()]:
            return []

        self.ftp.cwd(self.trash.path)

        return [name.rsplit("/", 1)[-1] for name in self.ftp.nlst()]

    def to_trash(self, filename: str, destination: str) -> None:
        self.ftp.cwd(self.folder.root)

        if ftp_trash.TRASH_DIR not in [name.rsplit("/", 1)[-1] for name in self.ftp.nlst()]:
            self.ftp.mkd(self.trash.path.rstrip("/"))

        if destination in self.trash_names():
            raise FileExistsError("El destino ya existe en la papelera")

        self.ftp.rename(f"{self.folder.path}{filename}", f"{self.trash.path}{destination}")

    def from_trash(self, destination: str, filename: str) -> None:
        if self.find(filename) is not None:
            raise NameTaken()

        self.ftp.rename(f"{self.trash.path}{destination}", f"{self.folder.path}{filename}")

    def rename(self, source: str, target: str) -> None:
        self.ftp.rename(f"{self.folder.path}{source}", f"{self.folder.path}{target}")

    def sha(self, filename: str) -> str | None:
        self.ftp.cwd(self.folder.path)
        content = retrieve(self.ftp, filename, MAX_READ_BYTES)

        return None if content is None else digest(content)

    def upload(self, filename: str, content: bytes) -> None:
        self.ftp.cwd(self.folder.path)
        self.ftp.storbinary(f"STOR {filename}", io.BytesIO(content))

        try:
            size = self.ftp.size(filename)
        except error_perm:
            size = None                              # el servidor no admite SIZE: se comprueba el contenido

        if size != len(content) if size is not None else self.sha(filename) != digest(content):
            raise IncompleteUpload()


@contextmanager
def session(folder: OrgFolder, opened: Session | None = None):
    """`opened`: conexion de esta misma operacion que se aprovecha si sigue viva. Se cierra al terminar en cualquier caso."""

    if opened is not None and not opened.alive():
        opened.close()
        opened = None

    remote = opened or Session(ftp_service.connect(), folder)

    try:
        yield remote
    finally:
        remote.close()


def open_listed(folder: OrgFolder) -> Session:
    """Conexion con la carpeta ya leida. Quien la abre la cierra."""

    remote = Session(ftp_service.connect(), folder)

    try:
        remote.listing, remote.used = remote.names(), time.monotonic()
    except BaseException:
        remote.close()
        raise

    return remote


def assert_name_free(folder: OrgFolder, filename: str, own: str | None = None) -> None:
    """ANTES de reservar: el nombre final no existe (salvo que sea la foto actual del propio registro)."""

    with session(folder) as remote:
        found = remote.find(filename)

    if found is not None and found != own:
        raise NameTaken()


def _check_time(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise LeaseExpired()


def publish(operation: Operation, content: bytes, deadline: float, opened: Session | None = None, before_final=None) -> None:
    """Deja la foto con su nombre final. Repetirlo reconoce lo ya publicado por la operacion. `opened`: conexion de `open_listed` (alta recien reservada). `before_final`: ultima comprobacion
    antes de dar el nombre final; si lanza, solo queda el temporal de la operacion."""

    final, previous = safe_filename(operation.archivo), operation.anterior

    with session(folder_of(operation), opened) as remote:
        # La lista de antes de reservar solo evita una subida inutil: quien decide es la comprobacion de justo antes del renombrado.
        names = remote.names() if remote.listing is None else remote.listing
        found = remote.find(final, names)
        replacing = found is not None and found == previous

        if replacing:
            # Reemplazo con el MISMO nombre: la foto anterior sale antes a la papelera. Si ya salio, lo que hay es lo que publico esta operacion.
            if trash_name(operation, "anterior", previous) in remote.trash_names():
                if remote.sha(found) == operation.sha256:
                    return

                raise NameTaken()

            if remote.sha(found) == operation.sha256:
                return                               # es exactamente la misma foto: no hay nada que mover
        elif found is not None:
            # Solo una operacion RETOMADA puede encontrar su propio archivo: antes de reservar se comprobo que el nombre no existia.
            if operation.fence > 1 and found == final and remote.sha(found) == operation.sha256:
                return

            raise NameTaken()

        _check_time(deadline)
        temporary = temporary_name(operation)
        remote.upload(temporary, content)

        if before_final is not None:
            before_final()

        _check_time(deadline)

        if replacing:
            remote.to_trash(found, trash_name(operation, "anterior", previous))

        if remote.find(final) is not None:           # RNTO puede sobrescribir: se comprueba justo antes
            raise NameTaken()

        remote.rename(temporary, final)

        left = remote.names()

        if final not in left:
            raise IncompleteUpload()

        _discard_temporaries(remote, operation, left)           # de intentos anteriores de esta misma operacion


# --- E3.2: recepcion persistente. La foto queda con un nombre temporal ESTABLE (no lleva el `fence`): quien retome la operacion la encuentra aunque sea otra instancia. -------------------------


class StagedMissing(Exception):
    """La foto recibida ya no esta en el almacenamiento."""


def staged_name(operation: Operation) -> str:
    return safe_filename(f"{temporary_prefix(operation)}recibida{os.path.splitext(operation.archivo)[1]}")


def stage(operation: Operation, content: bytes, deadline: float, opened: Session | None = None) -> None:
    """Sube la foto recibida con su nombre temporal y comprueba el tamano. Repetirlo la reescribe (el nombre es de la operacion). No toca el nombre final."""

    with session(folder_of(operation), opened) as remote:
        _check_time(deadline)
        remote.upload(staged_name(operation), content)


def read_staged(operation: Operation) -> bytes:
    """La foto recibida, para devolversela a su autora. StagedMissing si ya no esta."""

    with session(folder_of(operation)) as remote:
        remote.ftp.cwd(remote.folder.path)
        content = retrieve(remote.ftp, staged_name(operation), MAX_READ_BYTES)

    if content is None:
        raise StagedMissing()

    return content


def finalize(operation: Operation, deadline: float, before_final=None) -> bool:
    """Da a la foto recibida su nombre final. Repetirlo reconoce lo ya hecho por la propia operacion. `before_final`: ultima comprobacion antes del renombrado; si lanza, solo queda el temporal.
    True: ESTA ejecucion hizo el renombrado (sabe que el archivo final es de la operacion)."""

    final, staged = safe_filename(operation.archivo), staged_name(operation)

    with session(folder_of(operation)) as remote:
        names = remote.names()
        found = remote.find(final, names)

        if found is not None:
            # Con el temporal ya renombrado, lo que hay es de la operacion si tiene su contenido (se cayo entre renombrar y confirmar). Con el temporal aun presente, el nombre es de otro.
            if staged not in names and found == final and remote.sha(found) == operation.sha256:
                return False

            raise NameTaken()

        if staged not in names:
            raise StagedMissing()

        remote.ftp.cwd(remote.folder.path)

        try:
            size = remote.ftp.size(staged)
        except error_perm:
            size = None

        if size is not None and operation.bytes is not None and size != operation.bytes:
            raise IncompleteUpload()

        _check_time(deadline)

        if before_final is not None:
            before_final()

        _check_time(deadline)

        if remote.find(final) is not None:               # RNTO puede sobrescribir: se comprueba justo antes
            raise NameTaken()

        remote.rename(staged, final)
        left = remote.names()

        if final not in left:
            raise IncompleteUpload()

        _discard_temporaries(remote, operation, left)

        return True


def _discard_temporaries(remote: Session, operation: Operation, names: list[str]) -> None:
    for name in names:
        if name.startswith(temporary_prefix(operation)):
            remote.to_trash(name, trash_name(operation, f"tmp:{name}", operation.archivo))


def undo(operation: Operation, final_is_referenced, published: bool = True) -> None:
    """Retira lo que escribio un alta o un reemplazo que no se confirmo. Idempotente. `published=False`: esta ejecucion sabe que no llego a publicar; el archivo final no es suyo."""

    final, previous = safe_filename(operation.archivo), operation.anterior

    with session(folder_of(operation)) as remote:
        names = remote.names()
        _discard_temporaries(remote, operation, names)

        if not published:
            return

        found = final if final in names else None
        same_name = previous is not None and previous.lower() == final.lower()

        if same_name:
            stored = trash_name(operation, "anterior", previous)

            if stored not in remote.trash_names():
                return                               # la foto anterior nunca se movio: lo que hay es suyo

            if found is not None:
                if remote.sha(found) != operation.sha256:
                    return

                remote.to_trash(found, trash_name(operation, "final", final))

            remote.from_trash(stored, previous)
        elif found is not None and remote.sha(found) == operation.sha256 and not final_is_referenced():
            remote.to_trash(found, trash_name(operation, "final", final))


def retire_previous(operation: Operation, is_referenced) -> None:
    """Reemplazo confirmado con otro nombre: la foto anterior va a la papelera (salvo que otro registro la use)."""

    if not operation.anterior or operation.anterior.lower() == operation.archivo.lower() or is_referenced():
        return

    with session(folder_of(operation)) as remote:
        if operation.anterior in remote.names():
            remote.to_trash(operation.anterior, trash_name(operation, "anterior", operation.anterior))


def rename(operation: Operation) -> bool:
    """Lleva la foto al nombre nuevo. True si quedo (o ya estaba) con el nombre nuevo; False si no existe ninguna de las dos."""

    old, new = safe_filename(operation.anterior), safe_filename(operation.archivo)

    with session(folder_of(operation)) as remote:
        names = remote.names()
        found = remote.find(new, [name for name in names if name != old])

        if old not in names:
            return found == new

        if found is not None:
            raise NameTaken()

        remote.rename(old, new)

        return True


def undo_rename(operation: Operation) -> None:
    """El registro no acepto el nombre nuevo: el archivo vuelve al que el registro conserva."""

    old, new = safe_filename(operation.anterior), safe_filename(operation.archivo)

    with session(folder_of(operation)) as remote:
        names = remote.names()

        if new in names and remote.find(old, [name for name in names if name != new]) is None:
            remote.rename(new, old)


def retire_orphan(operation: Operation, is_referenced) -> None:
    """Renombrado de un registro que ya no existe: su foto va a la papelera si nadie la usa."""

    if is_referenced():
        return

    with session(folder_of(operation)) as remote:
        if operation.anterior in remote.names():
            remote.to_trash(operation.anterior, trash_name(operation, "anterior", operation.anterior))
