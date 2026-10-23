"""Carpeta de imagenes PROPIA de cada catalogo (docs/carpetas-imagenes-catalogo.md).

    Organizacion  ->  /public_html/Fotos/<Organizacion>/              (raiz de la organizacion, derivada de organizaciones.ruta_ftp_base)
      Catalogo    ->  /public_html/Fotos/<Organizacion>/<Carpeta>/    (catalogos.ruta_imagenes = "<Carpeta>/", RELATIVA a la raiz de la organizacion)

* El cliente envia SOLO el nombre humano de la carpeta ("Gerentes generales"); el backend arma la ruta. Nunca se acepta una ruta, ni `..`, `/`, `\\`, `:`, caracteres de control,
  puntos ni espacios al inicio o al final. Nombres validos: letras ASCII, numeros, espacios internos, guion y guion bajo (maximo 60). Los acentos y la ñ no se admiten todavia:
  el cliente FTP habla latin-1 por defecto y el servidor FTP podria crear un nombre distinto al esperado; se habilitaran tras probarlo contra el servidor real.
* Los nombres que empiezan con `_` estan reservados para carpetas del sistema (papelera de imagenes, logos).
* Una carpeta pertenece a UN catalogo de la organizacion. La comparacion es contra la ruta efectiva completa y sin distinguir mayusculas/minusculas.
  Los catalogos anteriores (ruta_imagenes vacia) usan la carpeta base de su organizacion y cuentan como ocupantes de esa ruta.
* Crear una carpeta que ya existe fisicamente y no esta asignada a otro catalogo NO destruye nada: se reutiliza. Si el alta del catalogo falla despues de crear una carpeta NUEVA,
  se intenta quitarla solo si esta VACIA. Nunca se borra una carpeta preexistente ni ningun archivo.
* Solo usa la API publica de `ftp_service` (`connect`, `remote_path` si existe, `resolve_folder`): mismo TLS, validaciones y sanitizacion; sin codigo FTP paralelo.
"""

import logging
import re
from dataclasses import dataclass
from urllib.parse import quote

from fastapi import HTTPException

from app.services.ftp_service import OrgFolder, UnsafeFtpValue, ftp_service, organization_root, safe_directory
from app.utils.ops_events import emit_error

logger = logging.getLogger(__name__)

MAX_FOLDER_LENGTH = 60

_FOLDER_RE = re.compile(r"[A-Za-z0-9_-]+(?: [A-Za-z0-9_-]+)*", re.ASCII)

MSG_REQUIRED = "Escribe el nombre de la carpeta de imágenes."
MSG_INVALID = (
    "El nombre de la carpeta no es válido. Usa letras, números, espacios, guion (-) y guion bajo (_), sin espacios al inicio o al final y hasta "
    f"{MAX_FOLDER_LENGTH} caracteres."
)
MSG_DUPLICATE = "La carpeta de imágenes ya está asignada a otro catálogo."
MSG_NO_STORAGE = "La organización no tiene almacenamiento de imágenes configurado."
MSG_FTP_FAILED = "No fue posible preparar la carpeta de imágenes."


def fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def validate_folder_name(value) -> str:
    """Nombre de carpeta seguro (tal cual, sin transformarlo). 400 si falta o no cumple."""

    if value is None or (isinstance(value, str) and value == ""):
        raise fail(400, "FOLDER_REQUIRED", MSG_REQUIRED)

    if (
        not isinstance(value, str)
        or value != value.strip()
        or not 1 <= len(value) <= MAX_FOLDER_LENGTH
        or not _FOLDER_RE.fullmatch(value)
        or value.startswith("_")
    ):
        raise fail(400, "INVALID_FOLDER", MSG_INVALID)

    return value


def relative_ref(name: str) -> str:
    """Valor que se guarda en catalogos.ruta_imagenes: relativo a la raiz de la organizacion."""

    return f"{name}/"


def _root(base) -> str:
    return organization_root(base)


def effective_path(base, ruta_imagenes) -> str | None:
    """Ruta FTP completa (absoluta y validada) donde viven las imagenes de un catalogo, o None si no hay almacenamiento.
    - ruta_imagenes vacia (catalogos anteriores)   -> carpeta base de la organizacion
    - ruta_imagenes relativa ("Gerentes/")         -> <raiz de la organizacion>/Gerentes/
    - ruta_imagenes absoluta (compatibilidad)      -> tal cual, pero validada y dentro de la raiz de la organizacion"""

    if not base:
        return None

    if not ruta_imagenes:
        return safe_directory(base)

    value = str(ruta_imagenes)

    if value.startswith("/"):
        return safe_directory(value)

    return safe_directory(f"{_root(base)}{value.strip('/')}/")


def images_folder(organization: dict, catalog: dict) -> OrgFolder:
    """Carpeta (ya validada y confinada a la organizacion) donde se suben y consultan las imagenes de ESTE catalogo. Una subida nunca resuelve la carpeta
    solo desde la organizacion: siempre pasa por el catalogo."""

    base = organization.get("ruta_ftp_base")
    path = effective_path(base, catalog.get("ruta_imagenes")) if catalog.get("ruta_imagenes") else None

    return ftp_service.resolve_folder(base, path)


def public_url(organization: dict, name: str) -> str | None:
    """URL publica de la carpeta del catalogo, solo si la organizacion tiene `url_publica_base` y esta apunta a su raiz (termina en la carpeta de la organizacion).
    En otro caso None: no se inventa una URL."""

    base_url = (organization.get("url_publica_base") or "").strip()
    base = organization.get("ruta_ftp_base")

    if not base_url or not base:
        return None

    root_name = _root(base).rstrip("/").rsplit("/", 1)[-1]

    if not base_url.rstrip("/").endswith("/" + root_name):
        return None

    return f"{base_url.rstrip('/')}/{quote(name)}/"


@dataclass
class FolderPlan:
    name: str                  # nombre fisico definitivo (el que ya existia, si difiere solo en mayusculas)
    reference: str             # valor para catalogos.ruta_imagenes
    folder: OrgFolder
    created: bool              # True solo si ESTA operacion creo la carpeta
    public_url: str | None = None


def _remote(service, path: str) -> str:
    remote_path = getattr(service, "remote_path", None)

    return remote_path(path) if remote_path else path


def _close(ftp) -> None:
    try:
        ftp.quit()
    except Exception:
        ftp.close()


class CatalogFolderService:
    def __init__(self, ftp=None):
        self.ftp = ftp or ftp_service

    # --- 1) validar y reservar ----------------------------------------------------------------------------------------------

    def prepare(self, organization: dict, folder_name, image_catalogs: list[dict]) -> FolderPlan:
        """Valida el nombre, comprueba que ningun otro catalogo de la organizacion use esa carpeta y la crea (o reutiliza) en el FTPS.
        `image_catalogs`: filas de catalogos de la organizacion con imagenes (`ruta_imagenes`, `permite_imagenes`)."""

        name = validate_folder_name(folder_name)
        base = organization.get("ruta_ftp_base")

        if not base:
            raise fail(400, "STORAGE_NOT_CONFIGURED", MSG_NO_STORAGE)

        try:
            root = OrgFolder(root=_root(base), path=_root(base))
            target = safe_directory(f"{root.root}{name}/")
        except UnsafeFtpValue:
            raise fail(400, "STORAGE_NOT_CONFIGURED", MSG_NO_STORAGE)

        for other in image_catalogs:
            try:
                taken = effective_path(base, other.get("ruta_imagenes"))
            except UnsafeFtpValue:
                continue

            if taken and taken.lower() == target.lower():
                raise fail(409, "FOLDER_ALREADY_ASSIGNED", MSG_DUPLICATE)

        try:
            actual, created = self._ensure(root, name)
        except Exception:
            logger.exception("No se pudo preparar la carpeta de imagenes de la organizacion")
            emit_error(route="/catalogs", method="POST")

            raise fail(502, "FOLDER_CREATE_FAILED", MSG_FTP_FAILED)

        folder = OrgFolder(root=root.root, path=safe_directory(f"{root.root}{actual}/"))

        return FolderPlan(actual, relative_ref(actual), folder, created, public_url(organization, actual))

    def _ensure(self, root: OrgFolder, name: str) -> tuple[str, bool]:
        service = self.ftp
        service._folder(root)

        ftp = service.connect()

        try:
            ftp.cwd(_remote(service, root.path))

            for entry in ftp.nlst():
                if entry.lower() == name.lower():
                    return entry, False                  # ya existe: se reutiliza, no se toca nada

            ftp.mkd(_remote(service, f"{root.path}{name}/").rstrip("/"))

            return name, True
        finally:
            _close(ftp)

    # --- 2) compensacion --------------------------------------------------------------------------------------------------

    def rollback(self, plan: FolderPlan) -> bool:
        """Si el alta del catalogo fallo: quita la carpeta SOLO si la creo esta operacion y esta vacia. Nunca borra archivos ni carpetas preexistentes."""

        if not plan.created:
            return False

        service = self.ftp

        try:
            ftp = service.connect()

            try:
                ftp.cwd(_remote(service, plan.folder.path))

                if [item for item in ftp.nlst() if item not in (".", "..")]:
                    logger.warning("La carpeta nueva de imagenes ya no esta vacia: no se retira")
                    return False

                ftp.cwd(_remote(service, plan.folder.root))
                ftp.rmd(plan.name)

                return True
            finally:
                _close(ftp)
        except Exception:
            logger.warning("No se pudo retirar la carpeta de imagenes creada por una operacion fallida", exc_info=True)
            emit_error(route="/catalogs", method="POST")

            return False


catalog_folder_service = CatalogFolderService()
