"""Fotografias privadas de usuarios en el FTPS, FUERA de `public_html` (no se publican por HTTP/HTTPS).

Archivo: `<home>/FotosPrivadas/<Organizacion>/Usuarios/<usuario_id>/<aleatorio>.png`. La referencia guardada es relativa a `FotosPrivadas`; la ruta completa la arma
siempre el servidor y cada segmento se valida. Nada de lo que escribe este modulo cae en las rutas de otros modulos (`/public_html/Fotos/`).
"""

import io
import logging
import re
import uuid
from ftplib import error_perm

from app.config import settings
from app.services.ftp_service import ftp_service

logger = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 1024 * 1024
USERS_DIR = "Usuarios"
_ORG = re.compile(r"[A-Za-z0-9_-]+(?: [A-Za-z0-9_-]+)*")
_USER = re.compile(r"[A-Za-z0-9-]{1,64}")
_FILE = re.compile(r"[0-9a-f]{32}\.png")


class UnsafePhotoReference(ValueError):
    pass


def organization_segment(ruta_ftp_base: str | None) -> str | None:
    """Nombre de carpeta de la organizacion segun su ruta base de imagenes (`/public_html/Fotos/<Org>/...`). None si la ruta no tiene esa forma."""

    parts = str(ruta_ftp_base or "").strip("/").split("/")

    if len(parts) >= 3 and parts[:2] == ["public_html", "Fotos"] and _ORG.fullmatch(parts[2]):
        return parts[2]

    return None


def parts_of(reference: str) -> tuple[str, str, str]:
    """(organizacion, usuario_id, archivo) de una referencia `<Org>/Usuarios/<usuario_id>/<archivo>.png`; cualquier otra forma se rechaza."""

    parts = str(reference or "").split("/")

    if len(parts) != 4 or parts[1] != USERS_DIR or not _ORG.fullmatch(parts[0]) or not _USER.fullmatch(parts[2]) or not _FILE.fullmatch(parts[3]):
        raise UnsafePhotoReference("referencia de fotografia no valida")

    return parts[0], parts[2], parts[3]


def new_reference(organization: str, usuario_id: str) -> str:
    reference = f"{organization}/{USERS_DIR}/{usuario_id}/{uuid.uuid4().hex}.png"
    parts_of(reference)

    return reference


class PrivatePhotoStorage:
    def __init__(self, service=None):
        self.service = service or ftp_service

    @staticmethod
    def _root(ftp) -> str:
        """`<home>/<carpeta privada>`. Si la sesion no empieza fuera de public_html no se escribe nada."""

        home = ftp.pwd().rstrip("/")

        if "public_html" in home.split("/"):
            raise UnsafePhotoReference("la sesion FTP empieza dentro de public_html")

        return f"{home}/{settings.ftp_private_photos_dir}"

    def _session(self, operation):
        ftp = self.service.connect()

        try:
            return operation(ftp, self._root(ftp))
        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def upload(self, reference: str, content: bytes) -> None:
        organization, usuario_id, _ = parts_of(reference)

        if len(content) > MAX_PHOTO_BYTES:
            raise UnsafePhotoReference("fotografia demasiado grande")

        def operation(ftp, root):
            folder = root

            for segment in ("", organization, USERS_DIR, usuario_id):
                folder = f"{folder}/{segment}" if segment else folder

                try:
                    ftp.mkd(folder)
                except error_perm:
                    pass                                   # ya existe; si no se pudo crear, la subida falla

            ftp.storbinary(f"STOR {root}/{reference}", io.BytesIO(content))

        self._session(operation)

    def read(self, reference: str) -> bytes | None:
        parts_of(reference)

        def operation(ftp, root):
            buffer = io.BytesIO()

            def collect(chunk):
                if buffer.tell() + len(chunk) > MAX_PHOTO_BYTES:
                    raise UnsafePhotoReference("fotografia demasiado grande")

                buffer.write(chunk)

            try:
                ftp.retrbinary(f"RETR {root}/{reference}", collect)
            except error_perm:
                return None

            return buffer.getvalue()

        return self._session(operation)

    def delete(self, reference: str) -> bool:
        """True si el archivo ya no esta (borrado o inexistente)."""

        parts_of(reference)

        def operation(ftp, root):
            try:
                ftp.delete(f"{root}/{reference}")
            except error_perm as error:
                return str(error).startswith("550")

            return True

        return self._session(operation)


private_photo_storage = PrivatePhotoStorage()
