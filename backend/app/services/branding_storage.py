"""Almacenamiento FTPS del logo de una organizacion (docs/logos-organizacion.md).

El archivo vive en `<ruta_ftp_base de la organizacion>/_branding/logo.<ext>`. La carpeta sale SIEMPRE de la ruta FTP base guardada en el servidor y se
valida con las mismas reglas de A-01 (`safe_directory`, `OrgFolder`); el nombre fisico lo genera el servidor (`logo.png|jpg|webp`), nunca el cliente. En BigQuery solo se guarda la
referencia RELATIVA (`_branding/logo.webp`), sin host, usuario ni ruta absoluta.

Este modulo solo usa la API publica de `ftp_service` (`connect`, `remote_path` si existe, `_folder`), igual que `ftp_trash`, asi que funciona con y sin la jaula FTP_CHROOT.
"""

import re
from io import BytesIO

from app.utils import perf
from app.services.ftp_service import OrgFolder, UnsafeFtpFilename, UnsafeFtpPath, ftp_service, organization_root, safe_directory

BRANDING_DIR = "_branding"
LOGO_STEM = "logo"
LOGO_EXTENSIONS = (".png", ".jpg", ".webp")                 # las tres que produce el procesamiento de imagenes (.jpeg se guarda como .jpg)
LOGO_FILENAMES = tuple(f"{LOGO_STEM}{extension}" for extension in LOGO_EXTENSIONS)

# Referencia interna que se guarda en BigQuery: relativa a la ruta FTP base, solo minusculas y un nombre de la lista.
_REF_RE = re.compile(rf"{BRANDING_DIR}/({'|'.join(re.escape(name) for name in LOGO_FILENAMES)})")

CONTENT_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}

MSG_REF = "Referencia de logo no permitida"


class LogoFileTooLarge(Exception):
    """El archivo del servidor supera el tope de lectura (no deberia ocurrir: se recodifica al subir)."""


def logo_filename(extension: str) -> str:
    name = f"{LOGO_STEM}{(extension or '').lower()}"

    if name not in LOGO_FILENAMES:
        raise UnsafeFtpFilename("Nombre de archivo no permitido")

    return name


def logo_ref(filename: str) -> str:
    """Referencia interna (relativa) para un nombre de logo generado por el servidor."""

    if filename not in LOGO_FILENAMES:
        raise UnsafeFtpFilename("Nombre de archivo no permitido")

    return f"{BRANDING_DIR}/{filename}"


def parse_logo_ref(ref) -> str:
    """Nombre del archivo a partir de la referencia guardada. Cualquier valor que no sea EXACTAMENTE `_branding/logo.<ext>` se rechaza (no se 'limpia')."""

    match = _REF_RE.fullmatch(ref) if isinstance(ref, str) else None

    if not match:
        raise UnsafeFtpPath(MSG_REF)

    return match.group(1)


def content_type_of(filename: str) -> str:
    return CONTENT_TYPES[filename[filename.rindex("."):]]


def branding_folder(organization_base_path) -> OrgFolder:
    """`<ruta_ftp_base>/_branding/`, confinada a la carpeta de la organizacion."""

    base = safe_directory(organization_base_path)

    return OrgFolder(root=organization_root(base), path=safe_directory(f"{base}{BRANDING_DIR}/"))


def _remote(service, path: str) -> str:
    remote_path = getattr(service, "remote_path", None)

    return remote_path(path) if remote_path else path


def _base_of(folder: OrgFolder) -> str:
    return folder.path[: -len(f"{BRANDING_DIR}/")]


def _close(ftp) -> None:
    try:
        ftp.quit()
    except Exception:
        ftp.close()


def _enter(ftp, service, folder: OrgFolder, create: bool) -> bool:
    """Entra en `_branding`. Con create=True lo crea si falta; si no existe y no se crea, devuelve False."""

    ftp.cwd(_remote(service, _base_of(folder)))

    if BRANDING_DIR not in ftp.nlst():
        if not create:
            return False

        ftp.mkd(_remote(service, folder.path).rstrip("/"))

    ftp.cwd(_remote(service, folder.path))

    return True


def store_logo(folder: OrgFolder, filename: str, content: bytes, service=None) -> None:
    service = service or ftp_service
    folder = service._folder(folder)

    if filename not in LOGO_FILENAMES:
        raise UnsafeFtpFilename("Nombre de archivo no permitido")

    ftp = service.connect()

    try:
        _enter(ftp, service, folder, create=True)
        ftp.storbinary(f"STOR {filename}", BytesIO(content))
    finally:
        _close(ftp)


def read_logo(folder: OrgFolder, filename: str, max_bytes: int, service=None) -> bytes | None:
    """Bytes del logo, o None si la carpeta o el archivo no existen."""

    service = service or ftp_service
    folder = service._folder(folder)

    if filename not in LOGO_FILENAMES:
        raise UnsafeFtpFilename("Nombre de archivo no permitido")

    ftp = service.connect()

    try:
        with perf.span(perf.CAT_STORAGE, "logo_locate", backend="ftps"):
            found = _enter(ftp, service, folder, create=False) and filename in ftp.nlst()

        if not found:
            return None

        buffer = bytearray()

        def collect(chunk: bytes) -> None:
            buffer.extend(chunk)

            if len(buffer) > max_bytes:
                raise LogoFileTooLarge()

        with perf.span(perf.CAT_STORAGE, "logo_download", backend="ftps"):
            ftp.retrbinary(f"RETR {filename}", collect)

        return bytes(buffer)
    finally:
        _close(ftp)


def delete_logos(folder: OrgFolder, keep: str | None = None, service=None) -> int:
    """Borra todos los `logo.<ext>` de la carpeta salvo `keep`. Devuelve cuantos archivos borro. Solo toca nombres de la lista fija."""

    service = service or ftp_service
    folder = service._folder(folder)

    ftp = service.connect()

    try:
        if not _enter(ftp, service, folder, create=False):
            return 0

        present = set(ftp.nlst())
        removed = 0

        for name in LOGO_FILENAMES:
            if name != keep and name in present:
                ftp.delete(name)
                removed += 1

        return removed
    finally:
        _close(ftp)
