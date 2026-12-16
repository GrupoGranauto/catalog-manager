"""A-07: procesamiento seguro de imagenes subidas por usuarios.

Todo lo que se publica por FTPS es una imagen GENERADA DE NUEVO por el backend:

    bytes recibidos -> limite de tamano (lectura por bloques) -> firma real
    -> Pillow la abre y la decodifica -> dimensiones/pixeles -> orientacion EXIF
    -> recodificacion sin metadatos -> bytes nuevos (<= MAX_FILE_SIZE) -> FTPS

La extension y el Content-Type son solo indicios; la autoridad es el contenido.
Un archivo que no pasa algo de esto se rechaza ANTES de abrir ninguna conexion FTP.
"""

import asyncio
import io
import warnings
from dataclasses import dataclass

from fastapi import HTTPException
from PIL import Image, ImageOps, features

from app.config import settings

# --- Limites ---------------------------------------------------------------

MAX_FILE_SIZE = 5 * 1024 * 1024          # bytes (tambien tras recodificar)
CHUNK_SIZE = 64 * 1024                   # lectura incremental del archivo subido

# Una foto de telefono (12-24 MP) cabe; una imagen "bomba" no. 30 MP son ~120 MB
# decodificados en RGBA: con max. 2 procesamientos simultaneos entra en 512 MiB.
MAX_WIDTH = 10_000
MAX_HEIGHT = 10_000
MAX_PIXELS = 30_000_000
MAX_CONCURRENT_PROCESSING = 2
processing_slots = asyncio.Semaphore(MAX_CONCURRENT_PROCESSING)          # uno para todo el proceso: la subida y el alta con foto

# El cuerpo de la peticion (multipart) puede pesar un poco mas que el archivo.
MULTIPART_OVERHEAD = 64 * 1024
MAX_UPLOAD_REQUEST_SIZE = MAX_FILE_SIZE + MULTIPART_OVERHEAD

# --- Formatos --------------------------------------------------------------

FORMAT_BY_EXTENSION = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}

CONTENT_TYPES = {
    "JPEG": {"image/jpeg", "image/jpg", "image/pjpeg"},
    "PNG": {"image/png", "image/x-png"},
    "WEBP": {"image/webp"},
}

# Content-Type que no dice nada del contenido y se acepta (la autoridad es el archivo).
NEUTRAL_CONTENT_TYPES = {"", "application/octet-stream"}

JPEG_QUALITIES = (90, 85, 75, 65, 50)

MSG_INVALID = "Archivo de imagen no válido"
MSG_TOO_LARGE = "La imagen supera el límite de 5 MB"
MSG_WEBP_UNAVAILABLE = "El servidor no puede procesar imágenes WEBP"


class ImageTooLarge(HTTPException):
    def __init__(self, max_size: int | None = None):
        # El limite por defecto (5 MB) conserva el mensaje de siempre; otro limite (p. ej. el logo, 2 MB) lo indica en el mensaje.
        detail = MSG_TOO_LARGE if max_size in (None, MAX_FILE_SIZE) else f"La imagen supera el límite de {max_size // (1024 * 1024)} MB"

        super().__init__(status_code=413, detail=detail)


class InvalidImage(HTTPException):
    def __init__(self, detail: str = MSG_INVALID):
        super().__init__(status_code=400, detail=detail)


@dataclass(frozen=True)
class ProcessedImage:
    data: bytes
    format: str
    width: int
    height: int


def _webp_supported() -> bool:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Pillow avisa si el binario WEBP no carga
        return bool(features.check("webp"))


WEBP_AVAILABLE = _webp_supported()

# Fallar al arrancar (no con la primera foto) si en produccion falta WEBP.
if settings.is_production and not WEBP_AVAILABLE:
    raise RuntimeError(
        "Pillow no tiene soporte WEBP en este entorno; no se puede iniciar en production"
    )


# --- Lectura limitada --------------------------------------------------------


async def read_upload_limited(
    upload,
    max_size: int = MAX_FILE_SIZE,
    chunk_size: int = CHUNK_SIZE,
) -> bytes:
    """Lee el archivo por bloques y se detiene en cuanto supera `max_size`.

    Nunca se hace `await upload.read()` completo: un archivo de 50 MB no llega a
    estar entero en memoria. Exactamente `max_size` bytes se acepta; un byte mas, no.
    """

    declared = getattr(upload, "size", None)

    if isinstance(declared, int) and declared > max_size:
        raise ImageTooLarge(max_size)

    buffer = bytearray()

    while True:
        chunk = await upload.read(chunk_size)

        if not chunk:
            break

        if len(buffer) + len(chunk) > max_size:
            raise ImageTooLarge(max_size)

        buffer += chunk

    return bytes(buffer)


# --- Deteccion y validacion ----------------------------------------------------


def sniff_format(head: bytes) -> str | None:
    """Formato segun los primeros bytes (primera barrera; luego decodifica Pillow)."""

    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"

    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"

    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"

    return None


def _check_content_type(content_type: str | None, fmt: str) -> None:
    """El Content-Type lo controla el cliente: solo se rechaza si DICE algo distinto."""

    declared = (content_type or "").split(";")[0].strip().lower()

    if declared in NEUTRAL_CONTENT_TYPES or declared in CONTENT_TYPES[fmt]:
        return

    raise InvalidImage()


def _normalize(img: Image.Image, fmt: str) -> Image.Image:
    """Modo de color valido para el formato, conservando la transparencia."""

    has_alpha = (
        "A" in img.getbands()
        or "transparency" in img.info
        or img.mode == "PA"
    )

    if fmt == "JPEG":
        return img if img.mode in ("L", "RGB") else img.convert("RGB")

    if fmt == "PNG":
        if img.mode in ("1", "L", "LA", "RGB", "RGBA") and "transparency" not in img.info:
            return img

        return img.convert("RGBA" if has_alpha else "RGB")

    # WEBP
    if img.mode in ("RGB", "RGBA"):
        return img

    return img.convert("RGBA" if has_alpha else "RGB")


def _encode(img: Image.Image, fmt: str, quality: int, lossless: bool) -> bytes:
    out = io.BytesIO()

    # Sin exif / icc_profile / xmp / pnginfo: no se pasa ninguno al guardar.
    if fmt == "JPEG":
        img.save(out, "JPEG", quality=quality, optimize=True)
    elif fmt == "PNG":
        img.save(out, "PNG", optimize=True)
    else:
        img.save(out, "WEBP", quality=quality, lossless=lossless, method=4)

    return out.getvalue()


def process_uploaded_image(
    content: bytes,
    extension: str,
    content_type: str | None = None,
    max_size: int | None = None,
) -> ProcessedImage:
    """Valida y recodifica una imagen subida. Lanza ImageTooLarge (413) o
    InvalidImage (400) con mensajes genericos (nunca errores internos de Pillow)."""

    expected = FORMAT_BY_EXTENSION.get((extension or "").lower())

    if max_size is None:
        max_size = MAX_FILE_SIZE              # se lee al llamar (no al definir): las pruebas ajustan el limite del modulo

    if expected is None:
        raise InvalidImage("Formato de imagen no permitido")

    if len(content) > max_size:
        raise ImageTooLarge(max_size)

    # 1) Firma real y coherencia con la extension (.jpg y .jpeg son ambos JPEG).
    sniffed = sniff_format(content[:16])

    if sniffed is None or sniffed != expected:
        raise InvalidImage()

    _check_content_type(content_type, expected)

    if expected == "WEBP" and not WEBP_AVAILABLE:
        raise InvalidImage(MSG_WEBP_UNAVAILABLE)

    lossless_webp = expected == "WEBP" and content[12:16] == b"VP8L"

    try:
        # `formats` limita el decodificador al formato esperado (nada de TIFF, GIF, etc.).
        with Image.open(io.BytesIO(content), formats=[expected]) as img:
            # 2) Dimensiones leidas de la cabecera, ANTES de decodificar los pixeles.
            #    Las protecciones de Pillow (DecompressionBombWarning/Error) siguen activas.
            width, height = img.size

            if (
                width < 1
                or height < 1
                or width > MAX_WIDTH
                or height > MAX_HEIGHT
                or width * height > MAX_PIXELS
            ):
                raise InvalidImage()

            # 3) Decodificacion completa: detecta archivos truncados o corruptos.
            img.load()

            # 4) Orientacion EXIF aplicada a los pixeles (la foto no queda girada).
            ImageOps.exif_transpose(img, in_place=True)

            img = _normalize(img, expected)

            # 5) Ningun metadato (EXIF, GPS, ICC, XMP, texto de PNG) pasa al archivo final.
            img.info = {}

            out_width, out_height = img.size

            # 6) Recodificacion: los bytes publicados los genera el backend.
            if expected == "PNG":
                data = _encode(img, "PNG", 0, False)
            elif expected == "WEBP" and lossless_webp:
                data = _encode(img, "WEBP", 75, True)  # en lossless, 75 = esfuerzo de compresion
            else:
                data = b""

                for quality in JPEG_QUALITIES:
                    data = _encode(img, expected, quality, False)

                    if len(data) <= max_size:
                        break

    except HTTPException:
        raise
    except Exception:  # noqa: BLE001  (cualquier fallo al decodificar = imagen no valida)
        raise InvalidImage()

    # 7) El resultado tambien respeta el limite.
    if len(data) > max_size:
        raise ImageTooLarge(max_size)

    # 8) Comprobacion final: lo que se va a publicar se abre como imagen del formato esperado.
    try:
        with Image.open(io.BytesIO(data), formats=[expected]) as check:
            check.load()
    except Exception:  # noqa: BLE001
        raise InvalidImage()

    return ProcessedImage(data=data, format=expected, width=out_width, height=out_height)
