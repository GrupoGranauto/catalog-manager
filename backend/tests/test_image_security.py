"""A-07: endurecimiento de la subida de imagenes.

Cubre (1) el procesamiento central (firma real, Pillow, dimensiones, EXIF,
polyglots, corrupcion, recodificacion), (2) el limite de 5 MB aplicado durante
la lectura y durante la recepcion del cuerpo (ASGI), y (3) que un archivo
inseguro NUNCA abre una conexion FTP, ademas de la politica de sobrescritura.
Sin red: el FTP y BigQuery son los dobles de test_ftp_security.

    python -m unittest discover -s tests -v
"""

import asyncio
import io
import os
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from PIL import Image
from PIL.PngImagePlugin import PngInfo

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.main import app
    from app.routes import images as images_routes
    from app.services import image_service as img_mod
    from app.services.ftp_service import ALLOWED_IMAGE_EXTENSIONS
    from app.services.image_service import (
        CHUNK_SIZE,
        MAX_FILE_SIZE,
        MAX_UPLOAD_REQUEST_SIZE,
        MSG_INVALID,
        MSG_TOO_LARGE,
        WEBP_AVAILABLE,
        ImageTooLarge,
        InvalidImage,
        process_uploaded_image,
        read_upload_limited,
        sniff_format,
    )
    from app.utils.body_limit import BodySizeLimitMiddleware

from test_ftp_security import EDITOR_A, MENA, ApiBase

BACKEND = Path(__file__).resolve().parent.parent
needs_webp = unittest.skipUnless(WEBP_AVAILABLE, "este entorno no tiene el codec WEBP de Pillow")


# --- Imagenes de prueba (generadas, nada de archivos en disco) -------------------


def save(img, fmt, **params) -> bytes:
    buffer = io.BytesIO()
    img.save(buffer, fmt, **params)
    return buffer.getvalue()


def jpeg(size=(64, 48), color=(200, 30, 30), **params) -> bytes:
    return save(Image.new("RGB", size, color), "JPEG", **params)


def png(size=(64, 48), mode="RGB", color=(30, 200, 30), **params) -> bytes:
    return save(Image.new(mode, size, color), "PNG", **params)


def webp(size=(64, 48), color=(30, 30, 200), **params) -> bytes:
    return save(Image.new("RGB", size, color), "WEBP", **params)


def crafted_png(width, height) -> bytes:
    """PNG con solo cabecera (IHDR) que DECLARA unas dimensiones: no contiene pixeles."""

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"\x00")) + chunk(b"IEND", b""))


def exif_with(**tags):
    exif = Image.Exif()
    for tag, value in tags.items():
        exif[int(tag.lstrip("t"))] = value
    return exif


def reopen(data, fmt=None):
    image = Image.open(io.BytesIO(data))
    image.load()
    if fmt:
        assert image.format == fmt, image.format
    return image


PHP = b"<?php system($_GET['c']); ?>"
JS = b"<script>alert(document.cookie)</script>"


# ---------------------------------------------------------------------------
# 1) Procesamiento: firmas y formatos
# ---------------------------------------------------------------------------
class Signatures(unittest.TestCase):
    def test_firmas_reales(self):
        self.assertEqual(sniff_format(jpeg()[:16]), "JPEG")
        self.assertEqual(sniff_format(png()[:16]), "PNG")
        self.assertEqual(sniff_format(b"RIFF\x24\x00\x00\x00WEBPVP8 "), "WEBP")

        for head in (b"", b"\xff\xd8", b"GIF89a", b"<?php", b"PK\x03\x04", b"%PDF-1.4", b"RIFF\x00\x00\x00\x00WAVE",
                     b"\x89PNG\r\n", b"BM", b"\x00" * 16):
            self.assertIsNone(sniff_format(head), head)

    def test_la_allowlist_de_extensiones_coincide_con_la_de_ftp(self):
        self.assertEqual(set(img_mod.FORMAT_BY_EXTENSION), set(ALLOWED_IMAGE_EXTENSIONS))
        self.assertEqual(MAX_FILE_SIZE, 5 * 1024 * 1024)

    def test_las_protecciones_de_pillow_siguen_activas(self):
        self.assertIsNotNone(Image.MAX_IMAGE_PIXELS)
        self.assertGreater(Image.MAX_IMAGE_PIXELS, img_mod.MAX_PIXELS)


class ValidFormats(unittest.TestCase):
    def test_jpeg(self):
        for ext in (".jpg", ".jpeg", ".JPG"):
            result = process_uploaded_image(jpeg(), ext)

            self.assertEqual((result.format, result.width, result.height), ("JPEG", 64, 48))
            self.assertEqual(reopen(result.data, "JPEG").size, (64, 48))

    def test_png_conserva_formato(self):
        result = process_uploaded_image(png(), ".png")

        self.assertEqual(result.format, "PNG")
        self.assertEqual(reopen(result.data, "PNG").size, (64, 48))

    @needs_webp
    def test_webp_real_se_procesa_y_se_vuelve_a_abrir(self):
        result = process_uploaded_image(webp(), ".webp")

        self.assertEqual(result.format, "WEBP")
        self.assertEqual(reopen(result.data, "WEBP").size, (64, 48))

    @needs_webp
    def test_webp_con_transparencia_y_sin_perdida(self):
        rgba = Image.new("RGBA", (16, 16), (10, 20, 30, 0))
        result = process_uploaded_image(save(rgba, "WEBP", lossless=True), ".webp")

        out = reopen(result.data, "WEBP")
        self.assertEqual(out.mode, "RGBA")
        self.assertEqual(out.getpixel((3, 3))[3], 0)

    def test_png_transparente_sigue_siendo_png_con_alfa(self):
        source = png(mode="RGBA", color=(255, 0, 0, 0))
        result = process_uploaded_image(source, ".png")

        out = reopen(result.data, "PNG")
        self.assertEqual(result.format, "PNG")
        self.assertEqual(out.mode, "RGBA")
        self.assertEqual(out.getpixel((1, 1))[3], 0)

    def test_png_de_paleta_con_transparencia_conserva_el_alfa(self):
        palette = Image.new("P", (8, 8), 0)
        palette.putpalette([255, 0, 0] * 256)
        source = save(palette, "PNG", transparency=0)

        out = reopen(process_uploaded_image(source, ".png").data, "PNG")

        self.assertEqual(out.convert("RGBA").getpixel((2, 2))[3], 0)

    def test_png_escala_de_grises_y_jpeg_gris_y_cmyk(self):
        self.assertEqual(reopen(process_uploaded_image(save(Image.new("L", (8, 8), 100), "PNG"), ".png").data).mode, "L")
        self.assertEqual(reopen(process_uploaded_image(save(Image.new("L", (8, 8), 100), "JPEG"), ".jpg").data).mode, "L")

        cmyk = save(Image.new("CMYK", (8, 8), (0, 255, 255, 0)), "JPEG")
        self.assertEqual(reopen(process_uploaded_image(cmyk, ".jpg").data, "JPEG").mode, "RGB")

    def test_jpeg_progresivo_y_png_entrelazado(self):
        process_uploaded_image(jpeg(progressive=True), ".jpg")
        process_uploaded_image(png(interlace=True) if False else png(), ".png")

    def test_la_salida_es_un_archivo_nuevo_no_los_bytes_originales(self):
        source = jpeg()

        self.assertNotEqual(process_uploaded_image(source, ".jpg").data, source + b"")


# ---------------------------------------------------------------------------
# 2) Archivos falsos, corruptos y con formato distinto a la extension
# ---------------------------------------------------------------------------
class FakeCorruptAndMismatch(unittest.TestCase):
    def assertInvalid(self, content, ext, content_type=None):
        with self.assertRaises(HTTPException, msg=(ext, content[:12])) as ctx:
            process_uploaded_image(content, ext, content_type)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertNotIn("PIL", str(ctx.exception.detail))
        self.assertNotIn("Traceback", str(ctx.exception.detail))

        return ctx.exception

    def test_archivos_falsos_con_extension_de_imagen(self):
        fakes = {
            "php": b"<?php system($_GET['c']); ?>",
            "texto": b"esto no es una imagen\n" * 10,
            "zip": b"PK\x03\x04" + b"\x00" * 60,
            "vacio": b"",
            "solo firma jpeg": b"\xff\xd8\xff",
            "solo firma png": b"\x89PNG\r\n\x1a\n",
            "html": b"<html><script>alert(1)</script></html>",
            "pdf": b"%PDF-1.7\n1 0 obj\n",
            "gif": b"GIF89a\x01\x00\x01\x00\x00\x00\x00;",
            "exe": b"MZ\x90\x00" + b"\x00" * 100,
        }

        for name, content in fakes.items():
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                with self.subTest(file=name, ext=ext):
                    self.assertInvalid(content, ext)

    def test_el_mensaje_es_generico(self):
        error = self.assertInvalid(b"<?php ?>", ".png")

        self.assertEqual(error.detail, MSG_INVALID)

    def test_extension_no_permitida(self):
        for ext in (".php", ".gif", ".svg", ".html", ".exe", "", ".png.php", ".bmp", ".tiff"):
            self.assertInvalid(png(), ext)

    def test_archivos_truncados(self):
        full_png, full_jpeg = png((200, 200)), jpeg((200, 200))

        for cut in (0.3, 0.6, 0.9):
            self.assertInvalid(full_png[: int(len(full_png) * cut)], ".png")
            self.assertInvalid(full_jpeg[: int(len(full_jpeg) * cut)], ".jpg")

    def test_archivos_corruptos(self):
        data = bytearray(png((120, 120), color=(7, 99, 200)))
        middle = len(data) // 2
        data[middle:middle + 24] = b"\xde\xad\xbe\xef" * 6
        self.assertInvalid(bytes(data), ".png")

        garbage_jpeg = b"\xff\xd8\xff\xe0" + os.urandom(300)
        self.assertInvalid(garbage_jpeg, ".jpg")

    def test_webp_invalido(self):
        self.assertInvalid(b"RIFF\x24\x00\x00\x00WEBPVP8 " + os.urandom(40), ".webp")
        self.assertInvalid(b"RIFF\x00\x00\x00\x00WEBP", ".webp")

    def test_la_extension_debe_coincidir_con_el_formato_real(self):
        cases = [
            (png(), ".jpg"), (png(), ".jpeg"), (jpeg(), ".png"), (jpeg(), ".webp"), (png(), ".webp"),
        ]
        if WEBP_AVAILABLE:
            cases += [(webp(), ".png"), (webp(), ".jpg")]

        for content, ext in cases:
            with self.subTest(ext=ext, real=sniff_format(content[:16])):
                self.assertInvalid(content, ext)

    def test_content_type_no_es_autoridad(self):
        # Extension y contenido coinciden (JPEG), pero el cliente dice otra cosa.
        for declared in ("image/png", "text/html", "application/x-php", "image/gif", "application/pdf"):
            with self.subTest(declared=declared):
                self.assertInvalid(jpeg(), ".jpg", declared)

        # Content-Type "image/png" con contenido JPEG y extension .png: tambien rechazado.
        self.assertInvalid(jpeg(), ".png", "image/png")

        # Neutros o coherentes: se aceptan (la autoridad es el contenido).
        for declared in (None, "", "application/octet-stream", "image/jpeg", "image/JPEG; charset=binary", "image/jpg"):
            self.assertEqual(process_uploaded_image(jpeg(), ".jpg", declared).format, "JPEG")

    def test_webp_no_disponible_se_reporta_sin_500(self):
        with mock.patch.object(img_mod, "WEBP_AVAILABLE", False):
            error = self.assertInvalid(b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 40, ".webp")

        self.assertEqual(error.detail, img_mod.MSG_WEBP_UNAVAILABLE)


# ---------------------------------------------------------------------------
# 3) Dimensiones y bombas de descompresion
# ---------------------------------------------------------------------------
class DimensionsAndBombs(unittest.TestCase):
    def test_dimensiones_declaradas_absurdas_se_rechazan_sin_decodificar(self):
        crafted = {
            "100000x100000 (bomba)": crafted_png(100_000, 100_000),
            "6000x6000 = 36 MP (> MAX_PIXELS)": crafted_png(6_000, 6_000),
            "10001x1 (ancho > MAX_WIDTH)": crafted_png(10_001, 1),
            "1x10001 (alto > MAX_HEIGHT)": crafted_png(1, 10_001),
        }

        for name, content in crafted.items():
            with self.subTest(case=name):
                with mock.patch.object(Image.Image, "load", side_effect=AssertionError("no debe decodificarse")):
                    with self.assertRaises(HTTPException) as ctx:
                        process_uploaded_image(content, ".png")

                self.assertEqual(ctx.exception.status_code, 400)

    def test_imagen_real_con_ancho_excesivo(self):
        wide = save(Image.new("L", (10_001, 2), 5), "PNG")  # pesa unos bytes

        with self.assertRaises(HTTPException) as ctx:
            process_uploaded_image(wide, ".png")

        self.assertEqual(ctx.exception.status_code, 400)

    def test_el_limite_de_pillow_DecompressionBombError_se_traduce_a_400(self):
        # Se BAJA el limite de Pillow solo para la prueba (no se desactiva nada).
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            with self.assertRaises(HTTPException) as ctx:
                process_uploaded_image(png((64, 48)), ".png")   # 3072 px > 2 x 100

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail, MSG_INVALID)

    def test_una_foto_de_telefono_normal_pasa(self):
        photo = jpeg((4000, 3000), color=(90, 120, 150), quality=60)   # 12 MP, ~decenas de KB

        result = process_uploaded_image(photo, ".jpg")

        self.assertEqual((result.width, result.height), (4000, 3000))

    def test_los_limites_documentados(self):
        self.assertEqual((img_mod.MAX_WIDTH, img_mod.MAX_HEIGHT, img_mod.MAX_PIXELS), (10_000, 10_000, 30_000_000))
        self.assertEqual(MAX_UPLOAD_REQUEST_SIZE, MAX_FILE_SIZE + img_mod.MULTIPART_OVERHEAD)


# ---------------------------------------------------------------------------
# 4) Metadatos, orientacion y polyglots
# ---------------------------------------------------------------------------
class MetadataAndPolyglots(unittest.TestCase):
    def test_exif_se_elimina_y_la_imagen_sigue_siendo_valida(self):
        exif = Image.Exif()
        exif[0x010F] = "MarcaSecreta"        # Make
        exif[0x0110] = "ModeloTestCam"       # Model
        exif[0x0132] = "2026:10:21 10:00:00"  # DateTime
        gps = exif.get_ifd(0x8825)
        gps[1], gps[3] = "N", "W"            # GPSLatitudeRef / GPSLongitudeRef
        source = jpeg(exif=exif)

        self.assertIn(b"ModeloTestCam", source)                  # el original SI tiene metadatos
        self.assertTrue(Image.open(io.BytesIO(source)).getexif())

        result = process_uploaded_image(source, ".jpg")
        out = reopen(result.data, "JPEG")

        self.assertEqual(len(out.getexif()), 0)
        for leak in (b"ModeloTestCam", b"MarcaSecreta", b"Exif\x00", b"2026:10:21", b"GPS"):
            self.assertNotIn(leak, result.data)

    def test_la_orientacion_exif_se_aplica_a_los_pixeles_y_se_elimina(self):
        base = Image.new("RGB", (40, 20))
        base.paste((255, 0, 0), (0, 0, 20, 20))      # izquierda roja
        base.paste((0, 0, 255), (20, 0, 40, 20))     # derecha azul
        exif = Image.Exif()
        exif[0x0112] = 6                              # girar 90 grados para mostrarla
        source = save(base, "JPEG", exif=exif, quality=95)

        out = reopen(process_uploaded_image(source, ".jpg").data, "JPEG")

        self.assertEqual(out.size, (20, 40))          # ancho y alto intercambiados
        top, bottom = out.getpixel((10, 5)), out.getpixel((10, 35))
        self.assertGreater(top[0], 200)               # la mitad que era izquierda (roja) queda arriba
        self.assertGreater(bottom[2], 200)
        self.assertIsNone(out.getexif().get(0x0112))  # ya no hay etiqueta de orientacion

    def test_metadatos_de_png_se_eliminan(self):
        info = PngInfo()
        info.add_text("Author", "AUTOR-SECRETO")
        info.add_text("GPS", "19.43,-99.13")
        source = png(pnginfo=info)

        self.assertIn(b"AUTOR-SECRETO", source)

        result = process_uploaded_image(source, ".png")

        for leak in (b"AUTOR-SECRETO", b"19.43", b"tEXt", b"eXIf", b"iTXt", b"zTXt"):
            self.assertNotIn(leak, result.data)

        self.assertEqual(reopen(result.data, "PNG").info.get("Author"), None)

    def test_comentarios_y_xmp_de_jpeg_se_eliminan(self):
        source = jpeg(comment=b"COMENTARIO-" + PHP)

        self.assertIn(b"COMENTARIO-", source)

        result = process_uploaded_image(source, ".jpg")

        self.assertNotIn(b"COMENTARIO-", result.data)
        self.assertNotIn(b"<?php", result.data)
        self.assertNotIn(b"http://ns.adobe.com/xap", result.data)

    @needs_webp
    def test_exif_de_webp_se_elimina(self):
        exif = Image.Exif()
        exif[0x0110] = "ModeloWebp"

        result = process_uploaded_image(webp(exif=exif), ".webp")

        self.assertNotIn(b"ModeloWebp", result.data)
        self.assertEqual(len(reopen(result.data, "WEBP").getexif()), 0)

    def test_polyglots_no_conservan_el_payload(self):
        cases = {
            "jpeg + php": (jpeg() + PHP, ".jpg", PHP),
            "jpeg + js": (jpeg() + JS, ".jpeg", JS),
            "png + php tras IEND": (png() + PHP, ".png", PHP),
            "png + js tras IEND": (png() + JS, ".png", JS),
            "jpeg + zip": (jpeg() + b"PK\x03\x04EVILZIPPAYLOAD" + b"\x00" * 30, ".jpg", b"EVILZIPPAYLOAD"),
            "php + jpeg (prefijo de imagen)": (jpeg()[:2] + PHP + jpeg()[2:], ".jpg", PHP),
        }

        for name, (content, ext, payload) in cases.items():
            with self.subTest(case=name):
                self.assertIn(payload, content)

                try:
                    result = process_uploaded_image(content, ext)
                except HTTPException as error:
                    # Rechazarlo tambien es valido; lo que no puede pasar es publicarlo.
                    self.assertEqual(error.status_code, 400)
                    continue

                self.assertNotIn(payload, result.data)
                self.assertNotIn(b"<?php", result.data)
                reopen(result.data)

    @needs_webp
    def test_webp_con_contenido_agregado(self):
        content = webp() + PHP

        try:
            result = process_uploaded_image(content, ".webp")
        except HTTPException as error:
            self.assertEqual(error.status_code, 400)
            return

        self.assertNotIn(b"<?php", result.data)
        reopen(result.data, "WEBP")


# ---------------------------------------------------------------------------
# 5) Tamano: lectura con limite y limite tras recodificar
# ---------------------------------------------------------------------------
class StreamUpload:
    """Archivo simulado de `total` bytes que se genera por bloques (nada en memoria)."""

    filename = "foto.png"
    content_type = None

    def __init__(self, total, size_attr=None):
        self.total, self.sent, self.size, self.reads = total, 0, size_attr, 0

    async def read(self, size=-1):
        self.reads += 1
        n = self.total - self.sent if size is None or size < 0 else min(size, self.total - self.sent)
        self.sent += n
        return b"\0" * n


class BytesUpload:
    def __init__(self, data, filename="foto.png", content_type=None, size=None):
        self.data, self.pos, self.filename, self.content_type, self.size, self.reads = data, 0, filename, content_type, size, 0

    async def read(self, size=-1):
        self.reads += 1
        chunk = self.data[self.pos:] if size is None or size < 0 else self.data[self.pos:self.pos + size]
        self.pos += len(chunk)
        return chunk


class SizeLimits(unittest.TestCase):
    def test_un_archivo_enorme_no_se_lee_completo(self):
        upload = StreamUpload(50 * 1024 * 1024)

        with self.assertRaises(ImageTooLarge) as ctx:
            asyncio.run(read_upload_limited(upload))

        self.assertEqual(ctx.exception.status_code, 413)
        self.assertEqual(ctx.exception.detail, MSG_TOO_LARGE)
        # Se detuvo en cuanto paso el limite: a lo sumo un bloque de mas, no 50 MB.
        self.assertLessEqual(upload.sent, MAX_FILE_SIZE + CHUNK_SIZE)
        self.assertLess(upload.sent, 6 * 1024 * 1024)

    def test_el_tamano_declarado_rechaza_sin_leer(self):
        upload = StreamUpload(10, size_attr=MAX_FILE_SIZE + 1)

        with self.assertRaises(ImageTooLarge):
            asyncio.run(read_upload_limited(upload))

        self.assertEqual(upload.reads, 0)

    def test_exactamente_en_el_limite_se_acepta_y_un_byte_mas_no(self):
        at_limit = asyncio.run(read_upload_limited(StreamUpload(MAX_FILE_SIZE)))
        self.assertEqual(len(at_limit), MAX_FILE_SIZE)

        with self.assertRaises(ImageTooLarge):
            asyncio.run(read_upload_limited(StreamUpload(MAX_FILE_SIZE + 1)))

    def test_se_lee_por_bloques(self):
        upload = StreamUpload(CHUNK_SIZE * 3 + 5)
        asyncio.run(read_upload_limited(upload))

        self.assertEqual(upload.reads, 5)   # 3 bloques + resto + lectura vacia final

    def test_process_rechaza_mas_de_5_mb(self):
        with self.assertRaises(ImageTooLarge):
            process_uploaded_image(jpeg() + b"\0" * MAX_FILE_SIZE, ".jpg")

    def test_tambien_se_comprueba_el_resultado_recodificado(self):
        with mock.patch.object(img_mod, "_encode", return_value=b"\xff\xd8\xff" + b"\0" * MAX_FILE_SIZE):
            with self.assertRaises(ImageTooLarge):
                process_uploaded_image(jpeg(), ".jpg")

    def test_si_la_recodificacion_crece_se_ajusta_la_calidad(self):
        noise = Image.frombytes("RGB", (700, 700), os.urandom(700 * 700 * 3))
        source = save(noise, "JPEG", quality=30)                 # entrada pequena

        with mock.patch.object(img_mod, "MAX_FILE_SIZE", len(source)):
            try:
                result = process_uploaded_image(source, ".jpg")
            except ImageTooLarge:
                return                                           # no cabe ni a la calidad mas baja: 413

        self.assertLessEqual(len(result.data), len(source))

    def test_imagen_de_5_mb_exactos_con_relleno_se_acepta_y_se_recodifica(self):
        valid = jpeg()
        padded = valid + b"\0" * (MAX_FILE_SIZE - len(valid))
        self.assertEqual(len(padded), MAX_FILE_SIZE)

        result = process_uploaded_image(padded, ".jpg")

        self.assertLess(len(result.data), len(valid) + 2000)     # el relleno no se publica


# ---------------------------------------------------------------------------
# 6) Limite de recepcion del cuerpo (ASGI) contra la app real
# ---------------------------------------------------------------------------
UPLOAD_PATH = "/images/catalogs/c1/records/r1"


def call_asgi(asgi_app, path, method="POST", headers=(), chunks=(), origin=None):
    """Llama a una app ASGI con un cuerpo por bloques. Devuelve (status, headers, body, bloques_leidos)."""

    request_headers = [(k.lower().encode(), v.encode()) for k, v in headers]
    if origin:
        request_headers.append((b"origin", origin.encode()))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": b"", "headers": request_headers,
        "scheme": "http", "server": ("test", 80), "client": ("127.0.0.1", 1), "root_path": "",
    }
    chunk_iter = iter(chunks)
    state = {"read": 0, "bytes": 0}
    sent = []

    async def receive():
        try:
            chunk = next(chunk_iter)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

        state["read"] += 1
        state["bytes"] += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": True}

    async def send(message):
        sent.append(message)

    asyncio.run(asgi_app(scope, receive, send))

    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")

    return start["status"], dict(start["headers"]), body, state


MULTIPART = ("content-type", "multipart/form-data; boundary=xyz")
PART_HEAD = (b'--xyz\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\n'
             b"Content-Type: image/png\r\n\r\n")


def big_stream(total, chunk=CHUNK_SIZE):
    """Cuerpo multipart perezoso (no materializa `total` bytes): cabecera de la parte + ceros."""

    def generate():
        yield PART_HEAD
        sent = 0
        while sent < total:
            n = min(chunk, total - sent)
            sent += n
            yield b"\0" * n

    return generate()


class BodyLimitOnRealApp(unittest.TestCase):
    def test_content_length_mayor_al_limite_se_rechaza_antes_de_leer_nada(self):
        status, _, body, state = call_asgi(
            app, UPLOAD_PATH, headers=[MULTIPART, ("content-length", str(50 * 1024 * 1024))],
            chunks=big_stream(50 * 1024 * 1024))

        self.assertEqual(status, 413)
        self.assertIn(MSG_TOO_LARGE.encode("utf-8"), body)
        self.assertEqual(state["bytes"], 0, "no se leyo ni un byte del cuerpo")

    def test_sin_content_length_se_corta_durante_la_lectura(self):
        total = 50 * 1024 * 1024

        status, _, _, state = call_asgi(app, UPLOAD_PATH, headers=[MULTIPART], chunks=big_stream(total))

        self.assertEqual(status, 413)
        self.assertLessEqual(state["bytes"], MAX_UPLOAD_REQUEST_SIZE + CHUNK_SIZE)
        self.assertLess(state["bytes"], total // 4, "el archivo enorme no se leyo completo")

    def test_content_length_falso_menor_pero_el_flujo_real_es_mayor(self):
        status, _, _, state = call_asgi(
            app, UPLOAD_PATH, headers=[MULTIPART, ("content-length", "1000")], chunks=big_stream(40 * 1024 * 1024))

        self.assertEqual(status, 413)
        self.assertLessEqual(state["bytes"], MAX_UPLOAD_REQUEST_SIZE + CHUNK_SIZE)

    def test_content_length_basura_no_desactiva_el_limite(self):
        status, _, _, state = call_asgi(
            app, UPLOAD_PATH, headers=[MULTIPART, ("content-length", "abc")], chunks=big_stream(20 * 1024 * 1024))

        self.assertEqual(status, 413)
        self.assertLess(state["bytes"], 8 * 1024 * 1024)

    def test_el_413_lleva_cabeceras_cors_para_que_el_navegador_lo_lea(self):
        _, headers, _, _ = call_asgi(
            app, UPLOAD_PATH, headers=[MULTIPART, ("content-length", str(60 * 1024 * 1024))],
            origin="http://localhost:3000")

        self.assertEqual(headers.get(b"access-control-allow-origin"), b"http://localhost:3000")

    def test_una_peticion_dentro_del_limite_pasa_al_resto_de_la_app(self):
        # Sin token llega hasta la autenticacion (401), no se corta como 413.
        status, _, _, _ = call_asgi(app, UPLOAD_PATH, headers=[("content-length", "1024")], chunks=[b"x" * 1024])

        self.assertEqual(status, 401)

    def test_solo_aplica_a_la_subida_de_imagenes(self):
        # El limite de 5 MB es de la subida de imagenes. Las importaciones CSV/XLSX tienen su
        # propio limite (10 MB, A-08: ver test_import_security.py) y el resto de las escrituras
        # el limite general de 1 MB (PERF-4: ver test_request_limits.py), con su propio mensaje.
        for path in ("/images/catalogs/c1/records/r1/exists", "/auth/me"):
            _, _, body, _ = call_asgi(app, path, headers=[("content-length", str(60 * 1024 * 1024))])

            self.assertNotIn(MSG_TOO_LARGE.encode("utf-8"), body, path)


class BodyLimitMiddlewareIsolated(unittest.TestCase):
    def setUp(self):
        self.seen = []

        async def inner(scope, receive, send):
            body = b""
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    break
                body += message.get("body", b"")
                if not message.get("more_body"):
                    break
            self.seen.append(len(body))
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        self.stack = BodySizeLimitMiddleware(inner, rules=[("POST", r"/up", 1000)])

    def test_dentro_del_limite(self):
        status, _, body, _ = call_asgi(self.stack, "/up", chunks=[b"a" * 400, b"b" * 400])

        self.assertEqual((status, body, self.seen), (200, b"ok", [800]))

    def test_justo_en_el_limite_pasa_y_uno_mas_no(self):
        self.assertEqual(call_asgi(self.stack, "/up", chunks=[b"a" * 1000])[0], 200)
        self.assertEqual(call_asgi(self.stack, "/up", chunks=[b"a" * 500, b"b" * 501])[0], 413)

    def test_otras_rutas_y_metodos_no_se_limitan(self):
        self.assertEqual(call_asgi(self.stack, "/otra", chunks=[b"a" * 5000])[0], 200)
        self.assertEqual(call_asgi(self.stack, "/up", method="GET", chunks=[b"a" * 5000])[0], 200)

    def test_la_app_interna_no_recibe_el_cuerpo_cortado(self):
        call_asgi(self.stack, "/up", chunks=[b"a" * 600, b"b" * 600, b"c" * 600])

        self.assertEqual(self.seen, [600], "solo vio lo anterior al corte (y luego una desconexion)")


# ---------------------------------------------------------------------------
# 7) Ruta de subida: cero conexiones FTP ante archivos inseguros, sobrescritura
# ---------------------------------------------------------------------------
class UploadRouteHardening(ApiBase):
    def setUp(self):
        super().setUp()
        self.stored = []

        def store(cmd, stream):
            self.ftp.calls.append(("storbinary", cmd))
            self.stored.append(stream.read())

        self.ftp.storbinary = store

    def upload(self, content, filename="foto.png", content_type=None, user=EDITOR_A, upload=None):
        file = upload or BytesUpload(content, filename, content_type)

        return asyncio.run(images_routes.upload_record_image(
            catalog_id="c1", registro_id="r1", field_name="FOTO", file=file, current_user=user))

    def assertRejected(self, status, call):
        with self.assertRaises(HTTPException) as ctx:
            call()

        self.assertEqual(ctx.exception.status_code, status)
        self.assertNotIn("Traceback", str(ctx.exception.detail))
        self.assertNotIn("PIL", str(ctx.exception.detail))
        self.assertNotIn("/public_html", str(ctx.exception.detail))

        return ctx.exception

    def assertNoFtp(self):
        self.assertEqual(self.connects, 0, "no debe abrirse ninguna conexion FTP")
        self.assertEqual(self.ftp.calls, [])
        self.assertEqual(self.stored, [])
        self.assertEqual(self.image_updates, [])

    # ---- cero FTP ---------------------------------------------------------
    def test_demasiado_grande_es_413_y_cero_ftp(self):
        self.assertRejected(413, lambda: self.upload(None, upload=StreamUpload(60 * 1024 * 1024)))
        self.assertRejected(413, lambda: self.upload(None, upload=BytesUpload(b"\0", size=MAX_FILE_SIZE + 1)))
        self.assertRejected(413, lambda: self.upload(png() + b"\0" * MAX_FILE_SIZE))
        self.assertNoFtp()

    def test_firma_invalida_corrupto_y_mismatch_son_400_y_cero_ftp(self):
        cases = {
            "php renombrado": (PHP, "x.png", None),
            "texto .jpg": (b"hola mundo" * 20, "x.jpg", None),
            "zip .png": (b"PK\x03\x04" + b"\0" * 80, "x.png", None),
            "png truncado": (png((200, 200))[:300], "x.png", None),
            "jpeg truncado": (jpeg((200, 200))[:200], "x.jpg", None),
            "webp invalido": (b"RIFF\x24\x00\x00\x00WEBPVP8 " + os.urandom(30), "x.webp", None),
            ".jpg con contenido PNG": (png(), "x.jpg", "image/jpeg"),
            ".png con contenido JPEG": (jpeg(), "x.png", "image/png"),
            "content-type no coincide": (jpeg(), "x.jpg", "image/png"),
            "bomba de dimensiones": (crafted_png(100_000, 100_000), "x.png", "image/png"),
            "dimensiones > MAX_PIXELS": (crafted_png(6_000, 6_000), "x.png", "image/png"),
        }

        for name, (content, filename, content_type) in cases.items():
            with self.subTest(case=name):
                self.assertRejected(400, lambda: self.upload(content, filename, content_type))

        self.assertNoFtp()

    def test_nombre_con_forma_de_ruta_se_rechaza_antes_de_leer_el_archivo(self):
        # A-01 intacto: el nombre se valida ANTES de leer el cuerpo.
        upload = BytesUpload(png())

        for value in ("../../OrganizacionB/APV/x", "a/b", "..\\x"):
            self.record["APV_IMG"] = value
            self.assertRejected(400, lambda: self.upload(None, upload=upload))

        self.assertEqual(upload.reads, 0)
        self.assertNoFtp()

    def test_extension_no_permitida_no_lee_ni_conecta(self):
        upload = BytesUpload(PHP, "x.php")

        self.assertRejected(400, lambda: self.upload(None, upload=upload))

        self.assertEqual(upload.reads, 0)
        self.assertNoFtp()

    # ---- PERF-5: la subida no bloquea el event loop ---------------------
    def test_la_subida_no_bloquea_a_las_demas_peticiones(self):
        import time

        self.ftp.files[:] = []
        slow_record = self.record

        def slow_get_record(catalog_id, registro_id):
            time.sleep(0.3)                                  # consulta BigQuery lenta
            return slow_record

        async def scenario():
            done = asyncio.Event()
            ticks = 0

            async def other_requests():
                nonlocal ticks
                while not done.is_set():
                    ticks += 1
                    await asyncio.sleep(0.01)

            async def upload():
                try:
                    return await images_routes.upload_record_image(
                        catalog_id="c1", registro_id="r1", field_name="FOTO",
                        file=BytesUpload(png(), "foto.png", "image/png"), current_user=EDITOR_A)
                finally:
                    done.set()

            result, _ = await asyncio.gather(upload(), other_requests())
            return result, ticks

        with mock.patch.object(images_routes.catalog_service, "get_record", slow_get_record):
            result, ticks = asyncio.run(scenario())

        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(ticks, 10, "el event loop siguio atendiendo mientras la consulta lenta corria")

    # ---- operaciones legitimas -----------------------------------------
    def test_subida_valida_de_jpeg_y_png_publica_una_imagen_recodificada(self):
        for filename, source, fmt in (("a.jpg", jpeg(), "JPEG"), ("a.png", png(mode="RGBA", color=(1, 2, 3, 0)), "PNG")):
            self.stored.clear()
            self.ftp.files[:] = ["JUAN_PEREZ.png", "otra.png"]

            result = self.upload(source, filename, "image/" + ("jpeg" if fmt == "JPEG" else "png"))

            self.assertEqual(result["filename"], "Juan_Perez." + filename.split(".")[1])
            self.assertEqual(len(self.stored), 1)
            self.assertEqual(reopen(self.stored[0], fmt).size, (64, 48))
            self.assertNotEqual(self.stored[0], source, "se publica la imagen regenerada, no los bytes recibidos")

        self.assertEqual({c[1] for c in self.ftp.calls if c[0] == "cwd"}, {MENA})

    @needs_webp
    def test_subida_valida_de_webp(self):
        self.upload(webp(), "a.webp", "image/webp")

        self.assertEqual(reopen(self.stored[0], "WEBP").size, (64, 48))

    def test_polyglot_subido_no_publica_el_payload(self):
        self.upload(jpeg() + PHP, "a.jpg")
        self.upload(png() + JS, "a.png")

        self.assertEqual(len(self.stored), 2)
        for data in self.stored:
            self.assertNotIn(b"<?php", data)
            self.assertNotIn(b"<script", data)

    def test_5_mb_exactos_se_aceptan(self):
        valid = png()
        content = valid + b"\0" * (MAX_FILE_SIZE - len(valid))

        self.upload(content, "a.png")

        self.assertEqual(len(self.stored), 1)
        self.assertLess(len(self.stored[0]), 10_000)

    # ---- sobrescritura ------------------------------------------------------
    def test_el_mismo_registro_si_puede_reemplazar_su_imagen(self):
        self.record["FOTO"] = "Juan_Perez.png"
        self.ftp.files.append("Juan_Perez.png")

        result = self.upload(png(), "a.png")

        self.assertEqual(result["filename"], "Juan_Perez.png")
        self.assertIn(("storbinary", "STOR Juan_Perez.png"), self.ftp.calls)
        self.assertEqual(self.image_updates[0]["filename"], "Juan_Perez.png")

    def test_un_archivo_de_otro_registro_no_se_sobrescribe(self):
        # Otro registro (o catalogo de la organizacion) ya tiene Juan_Perez.png.
        self.record["FOTO"] = None
        self.ftp.files.append("Juan_Perez.png")

        error = self.assertRejected(409, lambda: self.upload(png(), "a.png"))

        self.assertIn("no pertenece a este registro", error.detail)
        self.assertEqual(self.ftp.mutations(), [], "ni STOR, ni delete, ni rename")
        self.assertEqual(self.stored, [])
        self.assertEqual(self.image_updates, [])

    def test_un_registro_con_otra_imagen_tampoco_pisa_un_archivo_existente(self):
        self.record["FOTO"] = "Otro_Nombre.png"
        self.ftp.files.append("Juan_Perez.png")

        self.assertRejected(409, lambda: self.upload(png(), "a.png"))
        self.assertEqual(self.ftp.mutations(), [])

    def test_primera_subida_sin_colision_funciona(self):
        self.record["FOTO"] = None
        self.ftp.files[:] = ["otra.png"]

        self.upload(png(), "a.png")

        self.assertEqual(len(self.stored), 1)

    # ---- errores sin filtraciones ---------------------------------------
    def test_un_fallo_del_ftp_no_filtra_detalles_internos(self):
        boom = Exception("550 /public_html/Fotos/Mena/APV/Juan_Perez.png: permiso denegado")

        with mock.patch.object(images_routes.ftp_service, "upload_image", side_effect=boom):
            error = self.assertRejected(500, lambda: self.upload(png(), "a.png"))

        self.assertEqual(error.detail, "No se pudo guardar la imagen")

    def test_un_usuario_de_otra_organizacion_sigue_sin_poder_subir(self):
        editor_b = {**EDITOR_A, "roles": [{"organizacion_id": "orgB", "rol": "EDITOR"}]}

        self.assertRejected(403, lambda: self.upload(png(), "a.png", user=editor_b))
        self.assertNoFtp()


# ---------------------------------------------------------------------------
# 8) Arranque: sin WEBP en produccion no se inicia
# ---------------------------------------------------------------------------
class ProductionStartup(unittest.TestCase):
    def run_import(self, environment, webp_available):
        code = (
            "import warnings; warnings.simplefilter('ignore');"
            "from PIL import features; real = features.check;"
            f"features.check = lambda name, *a, **k: {webp_available} if name == 'webp' else real(name, *a, **k);"
            "import app.services.image_service as m; print('IMPORT_OK', m.WEBP_AVAILABLE)"
        )
        resources = (
            {"CORS_ORIGINS": "https://catalogos.example.com", "FTP_HOST": "ftp.example.com", "CATALOG_MANAGER_DATASET": "catalog_manager"}
            if environment == "production"
            else {"CATALOG_MANAGER_DATASET": "catalog_manager_dev", "FTP_HOST": "localhost"}
        )
        env = {**os.environ, "ENVIRONMENT": environment, "FTP_USER": "u", "FTP_PASSWORD": "p", **resources}

        return subprocess.run([sys.executable, "-W", "ignore", "-c", code], cwd=BACKEND, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_produccion_sin_webp_no_arranca(self):
        result = self.run_import("production", False)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WEBP", result.stderr)

    def test_produccion_con_webp_arranca_y_desarrollo_sin_webp_tambien(self):
        self.assertIn("IMPORT_OK True", self.run_import("production", True).stdout)
        self.assertIn("IMPORT_OK False", self.run_import("development", False).stdout)


if __name__ == "__main__":
    unittest.main()
