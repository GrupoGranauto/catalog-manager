"""A-01: path traversal y manipulacion de rutas/nombres en el FTP.

Cubre (1) las validaciones centrales de ftp_service, (2) que NINGUNA operacion
llega a conectarse al FTP con un valor inseguro, (3) que los campos IMAGEN no
aceptan rutas y (4) el ataque original: un EDITOR de la organizacion A intenta
mover/crear/borrar archivos en la organizacion B. Sin red: el FTP y BigQuery se
sustituyen por dobles que registran las llamadas.

    python -m unittest discover -s tests -v
"""

import asyncio
import io
import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.main import app, unsafe_ftp_value_handler
    from app.routes import catalogs as catalogs_routes
    from app.routes import images as images_routes
    from app.services import catalog_import_service as import_mod
    from app.services import catalog_service as catalog_mod
    from app.services import ftp_service as ftp_mod
    from app.services.image_cleanup_service import image_cleanup_service
    from app.services.ftp_service import (
        FTP_PHOTOS_ROOT,
        OrgFolder,
        UnsafeFtpFilename,
        UnsafeFtpPath,
        UnsafeFtpValue,
        ftp_service,
        image_filename,
        image_stem,
        organization_root,
        safe_directory,
        safe_filename,
    )

catalog_service = catalog_mod.catalog_service
REAL_UPDATE_RECORD = catalog_service.update_record  # antes de que los dobles la sustituyan

MENA = "/public_html/Fotos/Mena/APV/"
GRANAUTO = "/public_html/Fotos/Granauto/APV/"

BAD_FILENAMES = [
    "../x.png",
    "../../Mena/APV/test.png",
    "..\\x.png",
    "..\\Mena\\APV\\test.png",
    "a/b.png",
    "a\\b.png",
    ".",
    "..",
    "../",
    "../../",
    "/etc/passwd",
    "/public_html/Fotos/Granauto/APV/x.png",
    "x.php",
    "x.php.png",
    "archivo.exe",
    "archivo.jpg/otro",
    "nombre con / slash.jpg",
    "nombre con espacios.png",
    "nombre/otro.jpg",
    "",
    "   ",
    ".png",
    "x.png\n",
    "x\x00.png",
    "x.png\x00",
    "x\r.png",
    "%2e%2e%2fx.png",
    "..%2Fx.png",
    "a" * 101 + ".png",
    "ñandú.png",
    "foto.gif",
    "foto",
    None,
    123,
    b"x.png",
]

GOOD_FILENAMES = [
    "JUAN_PEREZ.jpg",
    "APV_001.jpeg",
    "MARIA-LOPEZ.png",
    "123456.webp",
    "a.png",
    "A" * 100 + ".png",
    "Foto.PNG",
]


class FakeFtp:
    """Doble del cliente FTP: registra cualquier llamada."""

    def __init__(self, files=None):
        self.files = list(files or [])
        self.calls = []

    def cwd(self, path):
        self.calls.append(("cwd", path))

    def nlst(self):
        return list(self.files)

    def storbinary(self, cmd, stream):
        self.calls.append(("storbinary", cmd))

    def delete(self, name):
        self.calls.append(("delete", name))

    def rename(self, old, new):
        self.calls.append(("rename", old, new))

    def mkd(self, path):
        self.calls.append(("mkd", path))

    def quit(self):
        self.calls.append(("quit",))

    def mutations(self):
        return [c for c in self.calls if c[0] in ("storbinary", "delete", "rename")]


class FtpTestCase(unittest.TestCase):
    def setUp(self):
        self.connects = 0
        self.ftp = FakeFtp(["JUAN_PEREZ.png", "otra.png"])

        def fake_connect():
            self.connects += 1
            return self.ftp

        patcher = mock.patch.object(ftp_service, "connect", fake_connect)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assertNoFtpActivity(self):
        self.assertEqual(self.connects, 0, "no debe abrirse ninguna conexion FTP")
        self.assertEqual(self.ftp.calls, [])


# ---------------------------------------------------------------------------
# 1) Validaciones centrales
# ---------------------------------------------------------------------------
class SafeFilename(unittest.TestCase):
    def test_nombres_validos(self):
        for name in GOOD_FILENAMES:
            self.assertEqual(safe_filename(name), name, name)

    def test_nombres_peligrosos_se_rechazan(self):
        for name in BAD_FILENAMES:
            with self.assertRaises(UnsafeFtpFilename, msg=repr(name)):
                safe_filename(name)

    def test_el_mensaje_es_generico_y_no_incluye_el_valor(self):
        with self.assertRaises(UnsafeFtpFilename) as ctx:
            safe_filename("../../Mena/APV/secreto.png")

        self.assertEqual(str(ctx.exception), "Nombre de archivo no permitido")


class SafeDirectory(unittest.TestCase):
    def test_rutas_validas(self):
        self.assertEqual(safe_directory(MENA), MENA)
        self.assertEqual(safe_directory("/public_html/Fotos/Mena/APV"), MENA)
        self.assertEqual(safe_directory("/public_html//Fotos/./Mena/APV/"), MENA)
        self.assertEqual(safe_directory(FTP_PHOTOS_ROOT), FTP_PHOTOS_ROOT)

    def test_rutas_peligrosas_se_rechazan(self):
        bad = [
            "/public_html/Fotos/../",
            "/public_html/Fotos/Mena/../Granauto/APV/",
            "/public_html/Fotos/Mena/APV/..",
            "/public_html/",
            "/public_html",
            "/",
            "/etc/",
            "/etc/passwd",
            "public_html/Fotos/Mena/APV/",
            "Fotos/Mena/",
            "../Fotos/Mena/",
            "//public_html/Fotos/Mena/",
            "/public_html/Fotos2/Mena/",
            "/public_html/FotosX/",
            "/public_html/Fotos/Mena\\APV/",
            "\\public_html\\Fotos\\Mena\\",
            "/public_html/Fotos/Me  na/",          # dos espacios seguidos
            "/public_html/Fotos/ Mena/",           # espacio al inicio
            "/public_html/Fotos/Mena /",           # espacio al final
            "/public_html/Fotos/Me\tna/",          # tabulador
            "/public_html/Fotos/Mena/%2e%2e/",
            "/public_html/Fotos/Mena/\x00/",
            "/public_html/Fotos/Mena/\n/",
            "",
            None,
            123,
        ]

        for path in bad:
            with self.assertRaises(UnsafeFtpPath, msg=repr(path)):
                safe_directory(path)


class OrganizationBoundary(unittest.TestCase):
    def test_la_raiz_de_la_organizacion_sale_de_su_ruta_base(self):
        self.assertEqual(organization_root(MENA), "/public_html/Fotos/Mena/")
        self.assertEqual(organization_root("/public_html/Fotos/Prueba/"), "/public_html/Fotos/Prueba/")
        self.assertEqual(
            organization_root("/public_html/Fotos/DelBravo/APV/"),
            "/public_html/Fotos/DelBravo/",
        )

    def test_la_raiz_de_fotos_no_es_una_organizacion(self):
        with self.assertRaises(UnsafeFtpPath):
            organization_root(FTP_PHOTOS_ROOT)

    def test_carpeta_valida_de_la_propia_organizacion(self):
        folder = ftp_service.resolve_folder(MENA)
        self.assertEqual((folder.root, folder.path), ("/public_html/Fotos/Mena/", MENA))

        sub = ftp_service.resolve_folder(MENA, "/public_html/Fotos/Mena/APV/Extra/")
        self.assertEqual(sub.path, "/public_html/Fotos/Mena/APV/Extra/")

    def test_no_se_puede_apuntar_a_otra_organizacion(self):
        for other in (
            GRANAUTO,
            "/public_html/Fotos/Huerpel/",
            "/public_html/Fotos/",
            "/public_html/",
            "/public_html/Fotos/MenaOtra/APV/",       # prefijo parecido, otra carpeta
            "/public_html/Fotos/Mena/../Granauto/APV/",
        ):
            with self.assertRaises(UnsafeFtpPath, msg=other):
                ftp_service.resolve_folder(MENA, other)

    def test_sin_ruta_base_no_hay_carpeta(self):
        for base in (None, "", "   "):
            with self.assertRaises(UnsafeFtpPath):
                ftp_service.resolve_folder(base)

    def test_una_ruta_base_insegura_se_rechaza(self):
        for base in ("/etc/", "/public_html/Fotos/../", "Fotos/Mena/", "/public_html/Fotos/"):
            with self.assertRaises(UnsafeFtpPath, msg=base):
                ftp_service.resolve_folder(base)

    def test_una_carpeta_no_se_puede_fabricar_a_mano(self):
        for root, path in (
            ("/etc/", "/etc/"),
            ("/public_html/Fotos/Mena/", GRANAUTO),
            ("/public_html/Fotos/", MENA),
            ("/public_html/Fotos/Granauto/", MENA),
            (MENA, MENA),
        ):
            with self.assertRaises(UnsafeFtpPath, msg=(root, path)):
                OrgFolder(root=root, path=path)


class ImageNames(unittest.TestCase):
    def test_mismo_criterio_de_siempre_para_nombres_normales(self):
        self.assertEqual(image_stem("Juan Perez"), "Juan_Perez")
        self.assertEqual(image_stem("  Maria Lopez  "), "Maria_Lopez")
        self.assertEqual(image_stem("J.R. Smith"), "J_R__Smith")
        self.assertEqual(image_stem("José Pérez"), "Jos__P_rez")
        self.assertEqual(image_stem(123456), "123456")
        self.assertEqual(image_filename("Juan Perez", ".png"), "Juan_Perez.png")
        self.assertEqual(image_filename("APV 001", ".JPEG"), "APV_001.jpeg")

    def test_valores_con_forma_de_ruta_se_rechazan_no_se_limpian(self):
        for value in (
            "../../Mena/APV/archivo",
            "../otra-organizacion/foto",
            "a/b",
            "..\\otra\\foto",
            "..",
            ".",
            "",
            "   ",
            None,
            True,
            "x\x00y",
            "x\ny",
            "Ana..Maria",
            "/etc/passwd",
            "/public_html/Fotos/Granauto/APV/x",
            "x" * 101,
        ):
            with self.assertRaises(UnsafeFtpFilename, msg=repr(value)):
                image_stem(value)

    def test_encodings_extranos_no_se_interpretan_llegan_inertes(self):
        # FastAPI entrega el valor ya decodificado (JSON: literal; URL: una vez).
        # Lo que llega aqui se valida tal cual y '%' nunca es un caracter permitido.
        for value in ("%2e%2e%2f", "%2E%2E/", "..%2F", "%252e%252e%252f"):
            try:
                stem = image_stem(value)
            except UnsafeFtpFilename:
                continue  # rechazado (contiene '/' o '..')

            self.assertNotIn("%", stem)
            self.assertNotIn("/", stem)
            self.assertNotIn(".", stem)
            safe_filename(stem + ".png")  # el resultado es un nombre valido

        for value in ("%2e%2e%2f", "%252e%252e%252f"):
            self.assertEqual(image_stem(value), value.replace("%", "_"))

    def test_extension_no_permitida(self):
        for ext in (".php", ".exe", ".gif", "png", "", ".png/", None, ".png.php"):
            with self.assertRaises(UnsafeFtpFilename, msg=repr(ext)):
                image_filename("foto", ext)


# ---------------------------------------------------------------------------
# 2) Cada operacion valida ANTES de conectar
# ---------------------------------------------------------------------------
class OperationsValidateBeforeConnecting(FtpTestCase):
    def setUp(self):
        super().setUp()
        self.folder = ftp_service.resolve_folder(MENA)

    def test_nombre_inseguro_en_todas_las_operaciones(self):
        for name in BAD_FILENAMES:
            ops = [
                lambda: ftp_service.upload_image(self.folder, name, b"x"),
                lambda: ftp_service.replace_image(self.folder, name, b"x"),
                lambda: ftp_service.delete_image(self.folder, name),
                lambda: ftp_service.file_exists(self.folder, name),
                lambda: ftp_service.rename_file(self.folder, name, "ok.png"),
                lambda: ftp_service.rename_file(self.folder, "ok.png", name),
            ]

            for op in ops:
                with self.assertRaises(UnsafeFtpFilename, msg=repr(name)):
                    op()

        self.assertNoFtpActivity()

    def test_carpeta_en_texto_crudo_no_se_acepta(self):
        for raw in (MENA, GRANAUTO, "/etc/", "../x/", None, 123):
            ops = [
                lambda: ftp_service.upload_image(raw, "a.png", b"x"),
                lambda: ftp_service.replace_image(raw, "a.png", b"x"),
                lambda: ftp_service.delete_image(raw, "a.png"),
                lambda: ftp_service.file_exists(raw, "a.png"),
                lambda: ftp_service.rename_file(raw, "a.png", "b.png"),
                lambda: ftp_service.list_directory(raw),
            ]

            for op in ops:
                with self.assertRaises(TypeError, msg=repr(raw)):
                    op()

        self.assertNoFtpActivity()

    def test_operaciones_validas_trabajan_solo_en_la_carpeta_de_la_organizacion(self):
        ftp_service.upload_image(self.folder, "NUEVA.png", b"x")
        ftp_service.replace_image(self.folder, "otra.png", b"x")
        self.assertTrue(ftp_service.delete_image(self.folder, "otra.png"))
        self.assertTrue(ftp_service.file_exists(self.folder, "JUAN_PEREZ.png"))
        self.assertTrue(ftp_service.rename_file(self.folder, "JUAN_PEREZ.png", "MARIA_LOPEZ.png"))
        ftp_service.list_directory(self.folder)

        cwds = {c[1] for c in self.ftp.calls if c[0] == "cwd"}
        self.assertEqual(cwds, {MENA})
        self.assertIn(("rename", "JUAN_PEREZ.png", "MARIA_LOPEZ.png"), self.ftp.calls)
        self.assertIn(("storbinary", "STOR NUEVA.png"), self.ftp.calls)

    def test_renombrar_sobre_un_archivo_existente_sigue_dando_error(self):
        with self.assertRaises(FileExistsError):
            ftp_service.rename_file(self.folder, "JUAN_PEREZ.png", "otra.png")

        self.assertEqual(self.ftp.mutations(), [])

    def test_las_operaciones_validas_siguen_sin_romperse_con_extension_mayuscula(self):
        self.assertTrue(ftp_service.file_exists(self.folder, "JUAN_PEREZ.png"))


class AppHandler(unittest.TestCase):
    def test_un_valor_inseguro_que_llegue_al_servicio_es_400_no_500(self):
        response = asyncio.run(unsafe_ftp_value_handler(None, UnsafeFtpFilename("Nombre de archivo no permitido")))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.body, b'{"detail":"Nombre de archivo no permitido"}')

    def test_el_manejador_esta_registrado(self):
        self.assertIn(UnsafeFtpValue, app.exception_handlers)


# ---------------------------------------------------------------------------
# 3) Rutas de la API: ataque entre organizaciones y operaciones legitimas
# ---------------------------------------------------------------------------
ORG_A = "orgA"
ORG_B = "orgB"

EDITOR_A = {
    "usuario_id": "u1",
    "email": "editor@a.mx",
    "is_super_admin": False,
    "roles": [{"organizacion_id": ORG_A, "rol": "EDITOR"}],
    "catalog_grants": [{"organizacion_id": ORG_A, "catalogo_id": "c1"}],
}


class ApiBase(FtpTestCase):
    """Organizacion A (carpeta Mena) con un catalogo de imagenes."""

    def setUp(self):
        super().setUp()

        self.catalog = {
            "catalogo_id": "c1",
            "organizacion_id": ORG_A,
            "permite_imagenes": True,
            "campo_nombre_imagen": "APV_IMG",
            "ruta_imagenes": None,
            "proyecto_bigquery": "p",
            "dataset_bigquery": "d",
            "tabla_bigquery": "t",
        }
        self.organization = {"ruta_ftp_base": MENA}
        self.fields = [
            {"campo_id": "1", "nombre_campo": "APV_IMG", "etiqueta": "Nombre", "tipo": "STRING",
             "obligatorio": False, "orden": 1, "activo": True},
            {"campo_id": "2", "nombre_campo": "FOTO", "etiqueta": "Foto", "tipo": "IMAGEN",
             "obligatorio": False, "orden": 2, "activo": True},
        ]
        self.record = {"registro_id": "r1", "APV_IMG": "Juan Perez", "FOTO": "JUAN_PEREZ.png"}

        self.updated = []
        self.image_updates = []
        self.deleted_records = []
        self.bq_queries = []

        class FakeBQ:
            def query(inner, sql, job_config=None):  # noqa: N805
                self.bq_queries.append(sql)
                raise AssertionError("no debe escribirse en BigQuery")

            def get_table(inner, ref):  # noqa: N805 - etapa 2: metadata de llaves sin migrar
                from google.api_core.exceptions import NotFound

                raise NotFound(ref)

        self.update_users = []

        def update_record(catalog_id, registro_id, data, user, current_record=None):
            self.updated.append(data)
            self.update_users.append(user)
            return {"status": "ok"}

        patchers = [
            mock.patch.object(catalog_service, "get_catalog", lambda cid: self.catalog),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: self.catalog["organizacion_id"]),
            mock.patch.object(catalog_service, "get_organization", lambda oid: self.organization),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: self.fields),
            mock.patch.object(catalog_service, "get_record", lambda catalog_id, registro_id: self.record),
            mock.patch.object(
                catalog_service, "get_record_image_files",
                lambda catalog_id, registro_id: [
                    {"field_name": "FOTO", "filename": str(self.record["FOTO"])}
                ] if self.record.get("FOTO") else [],
            ),
            mock.patch.object(catalog_service, "update_record", update_record),
            mock.patch.object(
                catalog_service, "update_image_filename",
                lambda **kw: self.image_updates.append(kw) or {"status": "ok"},
            ),
            mock.patch.object(
                catalog_service, "update_image_field",
                lambda **kw: self.image_updates.append(kw) or {"status": "ok"},
            ),
            mock.patch.object(
                catalog_service, "delete_record",
                lambda catalog_id, registro_id: self.deleted_records.append(registro_id) or {"status": "ok"},
            ),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda *a, **kw: None),
            mock.patch.object(images_routes.audit_service, "event", lambda *a, **kw: None),
            mock.patch.object(catalog_mod.bigquery_service, "client", FakeBQ()),
            # A-28: el estado durable de la limpieza vive en BigQuery; aqui se simula (la logica real se prueba en test_record_image_deletion).
            mock.patch.object(image_cleanup_service, "register_intent", lambda refs: None),
            mock.patch.object(image_cleanup_service, "confirm_deleted", lambda refs: None),
            mock.patch.object(image_cleanup_service, "cancel", lambda refs: None),
            mock.patch.object(image_cleanup_service, "_set_state", lambda *a, **k: True),
            mock.patch.object(image_cleanup_service, "referenced_elsewhere", lambda row: False),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def put(self, data, user=EDITOR_A):
        return catalogs_routes.update_catalog_record(
            catalog_id="c1", registro_id="r1", data=data, current_user=user
        )

    def assertRejected400(self, call):
        with self.assertRaises(HTTPException) as ctx:
            call()

        self.assertEqual(ctx.exception.status_code, 400)
        return ctx.exception.detail

    def assertNothingHappened(self):
        self.assertNoFtpActivity()
        self.assertEqual(self.updated, [], "no debe actualizarse el registro")
        self.assertEqual(self.image_updates, [], "no debe actualizarse ninguna imagen")
        self.assertEqual(self.deleted_records, [], "no debe borrarse el registro")
        self.assertEqual(self.bq_queries, [])


class OriginalAttackEditorOrgAvsOrgB(ApiBase):
    """Reproduce el hallazgo original (R-03)."""

    PATHS = [
        "../../OrganizacionB/APV/archivo",
        "../../Mena/APV/archivo",
        "../otra-organizacion/foto",
        "a/b",
        "..\\otra\\foto",
        "/public_html/Fotos/Granauto/APV/x",
    ]

    def test_campo_imagen_con_ruta_en_put_records_es_400_sin_efectos(self):
        # La validacion de campos IMAGEN vive en el servicio: aqui se usa el
        # update_record REAL; BigQuery es un doble que falla si se le escribe.
        payloads = self.PATHS + [
            "../../OrganizacionB/APV/archivo.png", "Mena/APV/foto.jpg",
            "/public_html/Fotos/foto.jpg", "x.php.png", "..", "foto sin extension",
        ]

        with mock.patch.object(catalog_service, "update_record", REAL_UPDATE_RECORD):
            for payload in payloads:
                detail = self.assertRejected400(lambda: self.put({"FOTO": payload}))
                self.assertIn("Nombre de archivo no permitido", detail)

        self.assertNothingHappened()

    def test_campo_que_nombra_la_imagen_con_ruta_no_provoca_renombrado(self):
        for payload in self.PATHS:
            self.assertRejected400(lambda: self.put({"APV_IMG": payload}))

        self.assertNothingHappened()
        self.assertEqual(self.ftp.mutations(), [], "ftp.rename NO debe ejecutarse")

    def test_ruta_del_catalogo_apuntando_a_la_organizacion_b_se_rechaza(self):
        # Aunque la configuracion del catalogo/organizacion estuviera manipulada.
        for catalog_path in (GRANAUTO, "/public_html/Fotos/OrganizacionB/APV/", "/public_html/", "/etc/"):
            self.catalog["ruta_imagenes"] = catalog_path
            self.assertRejected400(lambda: self.put({"APV_IMG": "Maria Lopez"}))

        self.catalog["ruta_imagenes"] = None
        self.organization["ruta_ftp_base"] = "/public_html/Fotos/Mena/../Granauto/APV/"
        self.assertRejected400(lambda: self.put({"APV_IMG": "Maria Lopez"}))

        self.assertNothingHappened()

    def test_registro_y_subida_con_valores_maliciosos(self):
        for payload in self.PATHS:
            self.assertRejected400(
                lambda: catalogs_routes.create_catalog_record(
                    catalog_id="c1", data={"APV_IMG": payload}, current_user=EDITOR_A
                )
            )

        self.assertNothingHappened()

    def test_creacion_directa_en_el_servicio_con_imagen_maliciosa(self):
        with self.assertRaises(HTTPException) as ctx:
            catalog_service.create_record("c1", {"FOTO": "../../OrganizacionB/APV/archivo.png"}, user="u")

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(self.bq_queries, [])

    def test_otro_usuario_de_la_organizacion_b_sigue_sin_acceso(self):
        editor_b = {**EDITOR_A, "roles": [{"organizacion_id": ORG_B, "rol": "EDITOR"}]}

        with self.assertRaises(HTTPException) as ctx:
            self.put({"APV_IMG": "Maria Lopez"}, user=editor_b)

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertNothingHappened()


def _valid_png() -> bytes:
    # A-07: la subida valida y recodifica la imagen, asi que el doble entrega una real.
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buffer, "PNG")

    return buffer.getvalue()


class UploadRoute(ApiBase):
    def upload(self, filename="foto.png", content=None, user=EDITOR_A):
        data = content if content is not None else _valid_png()

        class FakeUpload:
            def __init__(inner):  # noqa: N805
                inner.filename = filename
                inner._stream = io.BytesIO(data)

            async def read(inner, size=-1):  # noqa: N805
                return inner._stream.read(size)

        return asyncio.run(
            images_routes.upload_record_image(
                catalog_id="c1", registro_id="r1", field_name="FOTO",
                file=FakeUpload(), current_user=user,
            )
        )

    def test_subida_valida(self):
        result = self.upload()

        self.assertEqual(result["filename"], "Juan_Perez.png")
        self.assertNotIn("ftp_path", result)       # A-30: la ruta del servidor no sale al cliente
        self.assertIn(("storbinary", "STOR Juan_Perez.png"), self.ftp.calls)
        self.assertEqual({c[1] for c in self.ftp.calls if c[0] == "cwd"}, {MENA})
        self.assertEqual(self.image_updates[0]["filename"], "Juan_Perez.png")

    def test_nombre_guardado_con_forma_de_ruta_no_llega_al_ftp(self):
        for value in ("../../OrganizacionB/APV/x", "a/b", "..\\x"):
            self.record["APV_IMG"] = value
            self.assertRejected400(lambda: self.upload())

        self.assertNoFtpActivity()
        self.assertEqual(self.image_updates, [])

    def test_extension_no_permitida_y_ruta_de_organizacion_ajena(self):
        self.assertRejected400(lambda: self.upload(filename="x.php"))

        self.catalog["ruta_imagenes"] = GRANAUTO
        self.assertRejected400(lambda: self.upload())

        self.assertNoFtpActivity()

    def test_un_usuario_de_otra_organizacion_no_puede_subir(self):
        editor_b = {**EDITOR_A, "roles": [{"organizacion_id": ORG_B, "rol": "EDITOR"}]}

        with self.assertRaises(HTTPException) as ctx:
            self.upload(user=editor_b)

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertNoFtpActivity()


class ExistsRoute(ApiBase):
    def exists(self):
        return images_routes.check_record_image_exists(
            catalog_id="c1", registro_id="r1", field_name="FOTO", current_user=EDITOR_A
        )

    def test_consulta_valida(self):
        result = self.exists()

        self.assertEqual(result["status"], "available")
        self.assertEqual({c[1] for c in self.ftp.calls if c[0] == "cwd"}, {MENA})

    def test_valor_guardado_con_ruta_es_400_y_no_toca_el_ftp(self):
        for value in ("../../Mena/APV/x.png", "a/b.png", "..\\x.png", "x.php.png"):
            self.record["FOTO"] = value
            self.assertRejected400(self.exists)

        self.assertNoFtpActivity()

    def test_carpeta_de_otra_organizacion_es_400(self):
        self.catalog["ruta_imagenes"] = GRANAUTO
        self.assertRejected400(self.exists)
        self.assertNoFtpActivity()


class DeleteRoute(ApiBase):
    def delete(self):
        return catalogs_routes.delete_catalog_record(
            catalog_id="c1", registro_id="r1", current_user=EDITOR_A
        )

    def test_eliminacion_valida_mueve_la_foto_a_la_papelera_y_borra_el_registro(self):
        result = self.delete()

        self.assertEqual(result["deleted_images"], ["JUAN_PEREZ.png"])        # movida a la papelera (A-28), no borrada
        self.assertEqual(result["rejected_images"], [])
        self.assertNotIn("delete", {c[0] for c in self.ftp.calls})
        self.assertEqual(len([c for c in self.ftp.calls if c[0] == "rename"]), 1)
        self.assertEqual(self.deleted_records, ["r1"])

    def test_valor_guardado_malicioso_nunca_llega_al_ftp(self):
        for value in ("../../OrganizacionB/APV/foto.png", "a/b.png", "..\\x.png", "/etc/passwd"):
            self.connects = 0
            self.ftp.calls.clear()
            self.record["FOTO"] = value

            result = self.delete()

            self.assertEqual(result["rejected_images"], ["FOTO"])
            self.assertEqual(result["deleted_images"], [])
            self.assertEqual(self.connects, 0)
            self.assertEqual(self.ftp.calls, [])

    def test_carpeta_de_otra_organizacion_no_se_toca(self):
        self.catalog["ruta_imagenes"] = GRANAUTO

        result = self.delete()

        self.assertEqual(result["rejected_images"], ["FOTO"])
        self.assertEqual(self.connects, 0)


class LegitimateOperations(ApiBase):
    def test_crear_registro_sin_imagen(self):
        with mock.patch.object(
            catalog_service, "create_record", lambda catalog_id, data, user: {"status": "ok", "registro_id": "n1"}
        ):
            result = catalogs_routes.create_catalog_record(
                catalog_id="c1", data={"APV_IMG": "Ana Ruiz"}, current_user=EDITOR_A
            )

        self.assertEqual(result["registro_id"], "n1")
        self.assertNoFtpActivity()

    def test_actualizar_sin_cambiar_el_nombre_ni_la_imagen_no_usa_el_ftp(self):
        self.put({"APV_IMG": "Juan Perez"})
        self.put({"APV_IMG": "Juan Perez"})

        self.assertEqual(len(self.updated), 2)
        self.assertNoFtpActivity()

    def test_foto_enlazada_por_nombre_no_se_renombra_en_el_almacenamiento(self):
        # Varias filas pueden usar el mismo archivo: la fila solo pasa a apuntar al nombre nuevo.
        self.record = {"registro_id": "r1", "APV_IMG": "KICKS.png", "FOTO": "KICKS.png"}

        self.put({"APV_IMG": "VERSA.png"})

        self.assertNoFtpActivity()
        self.assertEqual([(u["field_name"], u["filename"]) for u in self.image_updates], [("FOTO", "VERSA.png")])

    def test_foto_enlazada_por_nombre_exige_un_nombre_de_archivo(self):
        self.record = {"registro_id": "r1", "APV_IMG": "KICKS.png", "FOTO": "KICKS.png"}

        self.assertRejected400(lambda: self.put({"APV_IMG": "Versa nuevo"}))
        self.assertNothingHappened()

    def test_cambiar_el_nombre_renombra_la_foto_con_el_mismo_criterio_que_la_subida(self):
        self.put({"APV_IMG": "Maria Lopez"})

        self.assertEqual(self.updated, [{"APV_IMG": "Maria Lopez"}])
        self.assertIn(("rename", "JUAN_PEREZ.png", "Maria_Lopez.png"), self.ftp.calls)
        self.assertEqual({c[1] for c in self.ftp.calls if c[0] == "cwd"}, {MENA})
        self.assertEqual(self.image_updates[0]["filename"], "Maria_Lopez.png")
        self.assertEqual(self.image_updates[0]["field_name"], "FOTO")

    def test_el_nombre_de_renombrado_coincide_con_el_de_una_subida(self):
        value = "José María-Pérez 2"
        self.assertEqual(image_filename(value, ".png"), image_filename(value, ".png"))
        self.put({"APV_IMG": value})

        renamed_to = [c[2] for c in self.ftp.calls if c[0] == "rename"][0]
        self.assertEqual(renamed_to, image_filename(value, ".png"))

    def test_si_el_nombre_resultante_es_igual_no_hay_renombrado(self):
        self.record["FOTO"] = "Juan_Perez.png"
        self.record["APV_IMG"] = "Juan Perez"

        self.put({"APV_IMG": "Juan_Perez"})

        self.assertEqual(self.updated, [{"APV_IMG": "Juan_Perez"}])
        self.assertEqual(self.ftp.mutations(), [])

    def test_renombrar_sobre_un_archivo_existente_da_409_como_siempre(self):
        self.ftp.files.append("Maria_Lopez.png")

        with self.assertRaises(HTTPException) as ctx:
            self.put({"APV_IMG": "Maria Lopez"})

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self.ftp.mutations(), [])

    def test_catalogo_sin_imagenes_no_aplica_la_restriccion_del_nombre(self):
        self.catalog["permite_imagenes"] = False
        self.fields = [f for f in self.fields if f["tipo"] != "IMAGEN"]

        self.put({"APV_IMG": "Ana/Beto"})

        self.assertEqual(self.updated, [{"APV_IMG": "Ana/Beto"}])
        self.assertNoFtpActivity()

    def test_campo_imagen_acepta_null_y_nombres_validos(self):
        for value in (None, "", "foto.jpg", "JUAN_PEREZ.png"):
            self.put({"FOTO": value})

        self.assertEqual(len(self.updated), 4)


# ---------------------------------------------------------------------------
# 4) Importaciones: tambien escriben campos IMAGEN
# ---------------------------------------------------------------------------
class ImportPaths(unittest.TestCase):
    def test_importar_registros_rechaza_rutas_en_campos_imagen(self):
        for value in ("../../Mena/APV/x.png", "a/b.png", "..\\x.png", "x.php.png", "/etc/passwd", "foto"):
            with self.assertRaises(ValueError, msg=value):
                import_mod.parse_value_strict(value, "IMAGEN")

        self.assertEqual(import_mod.parse_value_strict("foto.jpg", "IMAGEN"), ("foto.jpg", "STRING"))

    def test_crear_catalogo_desde_archivo_deja_en_null_un_valor_inseguro(self):
        self.assertEqual(import_mod.cast_value("../../x.png", "IMAGEN"), (None, "STRING"))
        self.assertEqual(import_mod.cast_value("a/b.png", "IMAGEN"), (None, "STRING"))
        self.assertEqual(import_mod.cast_value("foto.png", "IMAGEN"), ("foto.png", "STRING"))
        self.assertEqual(import_mod.cast_value(None, "IMAGEN"), (None, "STRING"))


if __name__ == "__main__":
    unittest.main()
