import posixpath
import re
import ssl
from dataclasses import dataclass
from ftplib import FTP, FTP_TLS, error_perm
from io import BytesIO

from app.config import settings
from app.environments import LOCAL_FTP_HOST
from app.utils import perf


# ---------------------------------------------------------------------------
# Validaciones centrales (A-01). Ninguna operacion FTP puede ejecutarse con un
# nombre de archivo o una ruta que no hayan pasado por aqui; las validaciones se
# hacen ANTES de abrir la conexion, asi que un valor malicioso nunca llega al
# servidor FTP.
# ---------------------------------------------------------------------------

FTP_PHOTOS_ROOT = "/public_html/Fotos/"

ALLOWED_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")

# Nombre base: 1-100 caracteres [A-Za-z0-9_-] + extension permitida. No admite
# puntos en el nombre base (bloquea "x.php.png"), ni separadores, ni espacios.
_FILENAME_RE = re.compile(
    r"[A-Za-z0-9_-]{1,100}\.(?:jpg|jpeg|png|webp)",
    re.ASCII | re.IGNORECASE,
)
# Segmento de ruta: letras ASCII, numeros, guion y guion bajo; se admiten espacios INTERNOS simples (carpetas reales como "Gerentes generales"). Nunca puntos, separadores,
# espacios al inicio o al final, acentos ni caracteres de control.
_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-]+(?: [A-Za-z0-9_-]+)*", re.ASCII)
_STEM_INVALID_CHARS_RE = re.compile(r"[^A-Za-z0-9_-]", re.ASCII)
MAX_STEM_LENGTH = 100

MSG_FILENAME = "Nombre de archivo no permitido"
MSG_PATH = "Ruta de imagen no permitida"


class UnsafeFtpValue(ValueError):
    """Nombre o ruta FTP que no cumple las reglas. Los mensajes son genericos a
    proposito: no se devuelve el valor recibido ni detalles del servidor."""


class UnsafeFtpFilename(UnsafeFtpValue):
    pass


class UnsafeFtpPath(UnsafeFtpValue):
    pass


def _has_control_chars(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def safe_filename(name) -> str:
    """Devuelve el nombre tal cual si es un nombre de archivo de imagen valido;
    si no, lanza UnsafeFtpFilename. Nunca transforma el valor."""

    if not isinstance(name, str) or not _FILENAME_RE.fullmatch(name):
        raise UnsafeFtpFilename(MSG_FILENAME)

    return name


def image_stem(value) -> str:
    """Parte base (sin extension) de un nombre de imagen a partir de un valor de
    negocio (p. ej. el campo que nombra la imagen). Es el UNICO criterio que usan
    la subida y el renombrado.

    - Un valor con forma de ruta ('/', '\\', '..', caracteres de control) se
      RECHAZA, no se "limpia": nunca se acepta algo que intente indicar un
      directorio.
    - El resto se normaliza como siempre: lo que no sea [A-Za-z0-9_-] pasa a '_'.
    """

    if value is None or isinstance(value, bool):
        raise UnsafeFtpFilename(MSG_FILENAME)

    text = str(value).strip()

    if (
        not text
        or text in (".", "..")
        or ".." in text
        or "/" in text
        or "\\" in text
        or _has_control_chars(text)
    ):
        raise UnsafeFtpFilename(MSG_FILENAME)

    stem = _STEM_INVALID_CHARS_RE.sub("_", text)

    if not 1 <= len(stem) <= MAX_STEM_LENGTH:
        raise UnsafeFtpFilename(MSG_FILENAME)

    return stem


def image_filename(value, extension: str) -> str:
    """Nombre final de archivo (base + extension) para subir o renombrar."""

    if (
        not isinstance(extension, str)
        or extension.lower() not in ALLOWED_IMAGE_EXTENSIONS
    ):
        raise UnsafeFtpFilename(MSG_FILENAME)

    return safe_filename(image_stem(value) + extension.lower())


def safe_directory(path) -> str:
    """Normaliza (POSIX) y valida un directorio FTP. Debe ser absoluto, estar
    dentro de /public_html/Fotos/ y no contener '..' (se rechaza, no se
    'resuelve'), '\\', caracteres de control ni segmentos fuera de [A-Za-z0-9_-].
    Devuelve la ruta normalizada con '/' final."""

    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or "\\" in path
        or _has_control_chars(path)
    ):
        raise UnsafeFtpPath(MSG_PATH)

    if ".." in path.split("/"):
        raise UnsafeFtpPath(MSG_PATH)

    normalized = posixpath.normpath(path)
    directory = normalized.rstrip("/") + "/"

    if not directory.startswith(FTP_PHOTOS_ROOT):
        raise UnsafeFtpPath(MSG_PATH)

    segments = [s for s in directory.split("/") if s]

    if not all(_SEGMENT_RE.fullmatch(s) for s in segments):
        raise UnsafeFtpPath(MSG_PATH)

    return directory


def organization_root(base_path) -> str:
    """Carpeta raiz de la organizacion: /public_html/Fotos/<carpeta>/, derivada
    de la ruta FTP base que la organizacion tiene configurada en el servidor."""

    directory = safe_directory(base_path)
    remainder = directory[len(FTP_PHOTOS_ROOT):].strip("/")

    if not remainder:
        raise UnsafeFtpPath(MSG_PATH)

    return f"{FTP_PHOTOS_ROOT}{remainder.split('/')[0]}/"


@dataclass(frozen=True)
class OrgFolder:
    """Directorio FTP ya validado y confinado a la carpeta de UNA organizacion.
    Es lo unico que aceptan las operaciones de FTPService: no se puede pasar un
    texto crudo, asi que no se puede olvidar la validacion. Se crea con
    FTPService.resolve_folder()."""

    root: str
    path: str

    def __post_init__(self):
        if (
            self.root != organization_root(self.path)
            or safe_directory(self.path) != self.path
            or not self.path.startswith(self.root)
        ):
            raise UnsafeFtpPath(MSG_PATH)


def tls_context() -> ssl.SSLContext:
    """Contexto TLS EXPLICITO del cliente FTPS (A-35): cadena de confianza del sistema, nombre del servidor y vigencia verificados, TLS 1.2 o
    superior. Las tres propiedades se fijan aqui (no se depende de los valores por defecto de la version de Python) y hay pruebas que las
    comprueban. La verificacion del certificado y del nombre nunca se desactiva."""

    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True

    return context


class ImageTooLargeToRead(ValueError):
    """El archivo remoto supera el tope de lectura."""


def retrieve(ftp, name: str, max_bytes: int) -> bytes | None:
    """RETR acotado en la conexion dada. None solo si el servidor responde 550 (no existe)."""

    buffer = BytesIO()

    def collect(chunk):
        if buffer.tell() + len(chunk) > max_bytes:
            raise ImageTooLargeToRead("archivo demasiado grande")

        buffer.write(chunk)

    try:
        ftp.retrbinary(f"RETR {name}", collect)
    except error_perm as error:
        if str(error).startswith("550"):
            return None

        raise

    return buffer.getvalue()


class FTPService:

    # --- Validacion expuesta como parte del servicio ---------------------

    safe_filename = staticmethod(safe_filename)
    image_stem = staticmethod(image_stem)
    image_filename = staticmethod(image_filename)
    safe_directory = staticmethod(safe_directory)

    def resolve_folder(
        self,
        organization_base_path: str | None,
        catalog_path: str | None = None,
    ) -> OrgFolder:
        """Carpeta efectiva para un catalogo. La organizacion sale SIEMPRE de la
        ruta base guardada en el servidor (organizaciones.ruta_ftp_base); la
        ruta propia del catalogo, si existe, debe quedar dentro de esa carpeta."""

        if not organization_base_path:
            raise UnsafeFtpPath(MSG_PATH)

        root = organization_root(organization_base_path)
        path = safe_directory(catalog_path or organization_base_path)

        if not path.startswith(root):
            raise UnsafeFtpPath(MSG_PATH)

        return OrgFolder(root=root, path=path)

    @staticmethod
    def _folder(folder) -> OrgFolder:
        if not isinstance(folder, OrgFolder):
            raise TypeError(
                "Se requiere una carpeta validada (ftp_service.resolve_folder)"
            )

        return folder

    # --- Conexion ----------------------------------------------------------

    def connect(self):
        # PERF-1: handshake completo (TCP + AUTH TLS + login + PROT P).
        with perf.span(perf.CAT_STORAGE, "ftp_connect", backend="ftps"):
            return self._connect()

    def _connect(self):
        """Abre la conexion al FTP.

        Por defecto (FTP_SECURITY=tls) usa FTPS explicito (AUTH TLS) validando
        el certificado y el nombre del servidor, y cifra tambien el canal de
        datos (PROT P). FTP_SECURITY=plain solo existe para un FTP local/falso
        de desarrollo (A-35): en produccion o con un servidor real se rechaza.

        El certificado debe ser valido para FTP_HOST: en el hosting actual
        corresponde a svgs422.serverneubox.com.mx.
        """

        mode = settings.ftp_security.strip().lower()

        if mode not in ("tls", "plain"):
            raise ValueError(
                "FTP_SECURITY debe ser 'tls' o 'plain'"
            )

        if mode == "plain":
            # A-35: el FTP sin cifrar ya no es una "salida de emergencia". Solo se admite contra un FTP local/falso fuera de
            # produccion; con un servidor real o en produccion se rechaza antes de abrir cualquier conexion.
            if settings.is_production or not LOCAL_FTP_HOST.fullmatch(settings.ftp_host.strip()):
                raise ValueError(
                    "FTP_SECURITY=plain solo se admite con un FTP local fuera de produccion"
                )

            ftp = FTP()
        else:
            ftp = FTP_TLS(context=tls_context())

        try:
            ftp.connect(
                host=settings.ftp_host,
                port=settings.ftp_port,
                timeout=20
            )

            # Las credenciales solo se envian DESPUES de AUTH TLS, y los datos solo despues de PROT P (canal de datos cifrado).
            # Cualquier fallo (certificado, nombre, handshake, AUTH, login, PROT P) aborta: no hay reintento sin TLS.
            if mode == "tls":
                ftp.auth()

            ftp.login(
                user=settings.ftp_user,
                passwd=settings.ftp_password
            )

            if mode == "tls":
                ftp.prot_p()
        except BaseException:
            try:
                ftp.close()
            except Exception:
                pass

            raise

        return ftp

    # --- Operaciones -------------------------------------------------------
    # Todas validan carpeta y nombre ANTES de conectar.

    def list_photos_root(self):
        """Lista /public_html/Fotos/ (solo diagnostico de SUPER_ADMIN). La ruta
        es una constante, no viene de ningun cliente."""

        ftp = self.connect()

        try:
            ftp.cwd(FTP_PHOTOS_ROOT)

            return [
                item for item in ftp.nlst()
                if item not in [".", ".."]
            ]

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def list_directory(self, folder: OrgFolder):
        folder = self._folder(folder)

        ftp = self.connect()

        try:
            with perf.span(perf.CAT_STORAGE, "ftp_list", backend="ftps"):
                ftp.cwd(folder.path)

                return [
                    item for item in ftp.nlst()
                    if item not in [".", ".."]
                ]

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def file_exists(
        self,
        folder: OrgFolder,
        filename: str
    ) -> bool:
        folder = self._folder(folder)
        filename = safe_filename(filename)

        ftp = self.connect()

        try:
            with perf.span(perf.CAT_STORAGE, "ftp_exists_check", backend="ftps"):
                ftp.cwd(folder.path)

                files = ftp.nlst()

            return filename in files

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def read_image(self, folder: OrgFolder, filename: str, max_bytes: int) -> bytes | None:
        """Contenido de UN archivo de la carpeta, o None si no existe. Se corta en cuanto supera `max_bytes` (ImageTooLargeToRead): nunca se lee completo un archivo
        inesperado. Solo lectura."""

        folder = self._folder(folder)
        filename = safe_filename(filename)

        ftp = self.connect()

        try:
            with perf.span(perf.CAT_STORAGE, "ftp_read", backend="ftps"):
                ftp.cwd(folder.path)

                return retrieve(ftp, filename, max_bytes)

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def upload_image(
        self,
        folder: OrgFolder,
        filename: str,
        content: bytes
    ):
        folder = self._folder(folder)
        filename = safe_filename(filename)

        ftp = self.connect()

        try:
            ftp.cwd(folder.path)

            file_stream = BytesIO(content)

            ftp.storbinary(
                f"STOR {filename}",
                file_stream
            )

            return True

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def delete_image(
        self,
        folder: OrgFolder,
        filename: str
    ):
        folder = self._folder(folder)
        filename = safe_filename(filename)

        ftp = self.connect()

        try:
            ftp.cwd(folder.path)

            if filename in ftp.nlst():
                ftp.delete(filename)
                return True

            return False

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def replace_image(
        self,
        folder: OrgFolder,
        filename: str,
        content: bytes
    ):
        folder = self._folder(folder)
        filename = safe_filename(filename)

        ftp = self.connect()

        try:
            ftp.cwd(folder.path)

            if filename in ftp.nlst():
                ftp.delete(filename)

            file_stream = BytesIO(content)

            ftp.storbinary(
                f"STOR {filename}",
                file_stream
            )

            return True

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()

    def rename_file(
        self,
        folder: OrgFolder,
        old_filename: str,
        new_filename: str
    ):
        folder = self._folder(folder)
        old_filename = safe_filename(old_filename)
        new_filename = safe_filename(new_filename)

        ftp = self.connect()

        try:
            ftp.cwd(folder.path)

            files = ftp.nlst()

            if old_filename not in files:
                return False

            if new_filename in files:
                raise FileExistsError(
                    f"Ya existe el archivo {new_filename}"
                )

            ftp.rename(
                old_filename,
                new_filename
            )

            return True

        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()


ftp_service = FTPService()
