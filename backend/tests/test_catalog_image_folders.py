"""Carpeta de imagenes propia de cada catalogo: validacion del nombre, ruta efectiva, duplicados, creacion en el FTPS (falso), compensacion, alta del catalogo,
enrutamiento de las subidas y permisos. Sin red y sin tocar el FTPS real.

    python -m unittest discover -s tests -v
"""

import identity_script
import asyncio
import ftplib
import json
import unittest
from types import SimpleNamespace
from unittest import mock
from dataset_stub import legacy_dataset_resolution

from fastapi import HTTPException

from test_authorization import arequest
from test_org_branding import ADMIN_A, ADMIN_B, EDITOR, NOBODY, SUPER, VIEWER, FakeFtpService
from test_org_branding import A, B

from app.main import app
from app.routes import catalogs as catalogs_routes
from app.services import catalog_folders as cf
from app.services import catalog_import_service as import_mod
from app.services import catalog_service as cs_mod
from app.services import ftp_service as ftp_mod
from app.services.audit_service import audit_service
from app.services.catalog_service import catalog_service
from app.utils import rate_limit as rl
from app.utils.auth import get_current_user

ORG = {"organizacion_id": A, "ruta_ftp_base": "/public_html/Fotos/DelBravo/APV/", "url_publica_base": None}
ROOT = "/public_html/Fotos/DelBravo"


def code_of(func, *args, **kwargs):
    with_error = None

    try:
        func(*args, **kwargs)
    except HTTPException as error:
        with_error = error

    assert with_error is not None, "no se lanzo HTTPException"

    return with_error.status_code, with_error.detail["code"], with_error.detail["message"]


def ftp_with(*folders, files=None):
    service = FakeFtpService()
    service.dirs |= {ROOT, "/public_html/Fotos/DelBravo/APV"} | {f"{ROOT}/{name}" for name in folders}

    for path, data in (files or {}).items():
        service.files[path] = data

    return service


# --- nombre de la carpeta ---------------------------------------------------------------------------------------------------------------

class FolderName(unittest.TestCase):
    def test_nombres_validos_incluidos_los_que_llevan_espacio_interno(self):
        for name in ("APV", "Gerentes", "Gerentes generales", "Vendedores_2026", "a-b", "Ventas 2026 Norte", "x", "A" * 60):
            with self.subTest(name=name):
                self.assertEqual(cf.validate_folder_name(name), name)

    def test_traversal_separadores_y_caracteres_peligrosos_se_rechazan(self):
        for name in ("..", "../x", "a/../b", "a/b", "/public_html/Fotos/x", "a\\b", "c:\\x", "a:b", "a:", ".oculta", "a.b", "a.", "a*", "a?", "a<b>", 'a"b', "a|b", "a;b",
                     "a\nb", "a\tb", "a\x00b", "a\x7fb", "%2e%2e", "a%20b", "~root", "$HOME", "a`b`", "a&b", "a=b", "a#b", "a@b", "a,b", "a'b", "http://x"):
            with self.subTest(name=name):
                self.assertEqual(code_of(cf.validate_folder_name, name)[:2], (400, "INVALID_FOLDER"))

    def test_espacios_al_inicio_al_final_o_dobles_se_rechazan_sin_recortar(self):
        for name in (" APV", "APV ", "  APV", "Gerentes  generales", " ", "\u00a0APV", "APV\u00a0"):
            with self.subTest(name=repr(name)):
                self.assertEqual(code_of(cf.validate_folder_name, name)[1], "INVALID_FOLDER")

    def test_vacio_o_ausente_es_obligatorio(self):
        for name in (None, ""):
            self.assertEqual(code_of(cf.validate_folder_name, name)[:2], (400, "FOLDER_REQUIRED"))

    def test_longitud_maxima_60(self):
        self.assertEqual(cf.validate_folder_name("a" * 60), "a" * 60)
        self.assertEqual(code_of(cf.validate_folder_name, "a" * 61)[1], "INVALID_FOLDER")

    def test_acentos_y_enie_no_se_admiten_todavia_por_el_juego_de_caracteres_del_ftp(self):
        for name in ("Gestión", "Peña", "ñandú", "日本", "emoji😀"):
            self.assertEqual(code_of(cf.validate_folder_name, name)[1], "INVALID_FOLDER", name)

    def test_nombres_reservados_para_el_sistema(self):
        for name in ("_papelera", "_branding", "_cualquiera"):
            self.assertEqual(code_of(cf.validate_folder_name, name)[1], "INVALID_FOLDER", name)

    def test_no_es_una_ruta_ni_un_valor_no_texto(self):
        for value in (123, ["APV"], {"a": 1}, True, b"APV"):
            self.assertEqual(code_of(cf.validate_folder_name, value)[1], "INVALID_FOLDER", repr(value))

    def test_el_mensaje_no_incluye_el_valor_enviado_ni_rutas(self):
        _, _, message = code_of(cf.validate_folder_name, "../../etc/passwd")

        for private in ("etc", "passwd", "public_html", ".."):
            self.assertNotIn(private, message)


class SegmentsInFtpValidation(unittest.TestCase):
    def test_la_validacion_ftp_central_admite_espacios_internos_y_nada_peligroso(self):
        self.assertEqual(ftp_mod.safe_directory(f"{ROOT}/Gerentes generales/"), f"{ROOT}/Gerentes generales/")

        for path in (f"{ROOT}/../x/", f"{ROOT}/Gerentes  generales/", f"{ROOT}/ Gerentes/", f"{ROOT}/Gerentes /", f"{ROOT}/a.b/", f"{ROOT}/a\\b/", "/etc/", f"{ROOT}/Peña/"):
            with self.subTest(path=path):
                with self.assertRaises(ftp_mod.UnsafeFtpPath):
                    ftp_mod.safe_directory(path)


# --- ruta efectiva y enrutamiento ---------------------------------------------------------------------------------------------------

class EffectivePaths(unittest.TestCase):
    def test_se_arma_siempre_desde_la_ruta_de_la_organizacion_y_el_nombre_seguro(self):
        self.assertEqual(cf.effective_path(ORG["ruta_ftp_base"], "Gerentes/"), f"{ROOT}/Gerentes/")
        self.assertEqual(cf.effective_path(ORG["ruta_ftp_base"], "Gerentes generales/"), f"{ROOT}/Gerentes generales/")
        self.assertEqual(cf.effective_path(ORG["ruta_ftp_base"], "APV/"), f"{ROOT}/APV/")

    def test_catalogos_anteriores_sin_ruta_usan_la_carpeta_base_de_su_organizacion(self):
        self.assertEqual(cf.effective_path(ORG["ruta_ftp_base"], None), f"{ROOT}/APV/")
        self.assertEqual(cf.effective_path(ORG["ruta_ftp_base"], ""), f"{ROOT}/APV/")

    def test_una_ruta_absoluta_heredada_se_acepta_solo_si_es_valida(self):
        self.assertEqual(cf.effective_path(ORG["ruta_ftp_base"], f"{ROOT}/Gerentes/"), f"{ROOT}/Gerentes/")

        with self.assertRaises(ftp_mod.UnsafeFtpPath):
            cf.effective_path(ORG["ruta_ftp_base"], "/etc/passwd/")

    def test_valores_guardados_manipulados_no_escapan_de_la_organizacion(self):
        for stored in ("../Otra/", "a/../../b/", "..", "x\\y/", "a.b/"):
            with self.subTest(stored=stored):
                with self.assertRaises(ftp_mod.UnsafeFtpPath):
                    cf.images_folder(ORG, {"ruta_imagenes": stored})

        # Una ruta absoluta de OTRA organizacion tampoco.
        with self.assertRaises(ftp_mod.UnsafeFtpPath):
            cf.images_folder(ORG, {"ruta_imagenes": "/public_html/Fotos/Mena/APV/"})

    def test_sin_almacenamiento_no_hay_ruta(self):
        self.assertIsNone(cf.effective_path(None, "Gerentes/"))

    def test_catalogos_distintos_resuelven_a_carpetas_distintas(self):
        catalog_a = {"ruta_imagenes": "APV/"}
        catalog_b = {"ruta_imagenes": "Gerentes/"}
        catalog_c = {"ruta_imagenes": "Gerentes generales/"}

        paths = [cf.images_folder(ORG, c).path for c in (catalog_a, catalog_b, catalog_c)]

        self.assertEqual(paths, [f"{ROOT}/APV/", f"{ROOT}/Gerentes/", f"{ROOT}/Gerentes generales/"])
        self.assertEqual(len(set(paths)), 3)

    def test_un_catalogo_anterior_sigue_subiendo_a_la_carpeta_base(self):
        self.assertEqual(cf.images_folder(ORG, {"ruta_imagenes": None}).path, f"{ROOT}/APV/")

    def test_url_publica_solo_si_apunta_a_la_raiz_de_la_organizacion(self):
        with_url = dict(ORG, url_publica_base="https://fotos.example.mx/Fotos/DelBravo/")

        self.assertEqual(cf.public_url(with_url, "Gerentes generales"), "https://fotos.example.mx/Fotos/DelBravo/Gerentes%20generales/")
        self.assertIsNone(cf.public_url(ORG, "Gerentes"))                                      # sin url_publica_base: no se inventa
        self.assertIsNone(cf.public_url(dict(ORG, url_publica_base="https://fotos.example.mx/otra/"), "Gerentes"))
        self.assertIsNone(cf.public_url(dict(ORG, ruta_ftp_base=None, url_publica_base="https://x/DelBravo/"), "Gerentes"))


# --- creacion en el FTPS (falso) ---------------------------------------------------------------------------------------------------

class Prepare(unittest.TestCase):
    def service(self, ftp):
        return cf.CatalogFolderService(ftp)

    def test_crea_la_carpeta_correcta_dentro_de_la_organizacion(self):
        ftp = ftp_with()
        plan = self.service(ftp).prepare(ORG, "Gerentes generales", [])

        self.assertIn(f"{ROOT}/Gerentes generales", ftp.dirs)
        self.assertEqual((plan.name, plan.reference, plan.created), ("Gerentes generales", "Gerentes generales/", True))
        self.assertEqual(plan.folder.path, f"{ROOT}/Gerentes generales/")

    def test_nada_se_toca_fuera_de_la_raiz_de_la_organizacion(self):
        ftp = ftp_with()
        self.service(ftp).prepare(ORG, "Gerentes", [])

        for visited in ftp.visited:
            self.assertTrue(visited.startswith(ROOT), visited)

    def test_carpeta_existente_se_reutiliza_sin_crear_ni_borrar(self):
        ftp = ftp_with("Gerentes", files={f"{ROOT}/Gerentes/Juan.webp": b"x"})
        before_dirs, before_files = set(ftp.dirs), dict(ftp.files)
        plan = self.service(ftp).prepare(ORG, "Gerentes", [])

        self.assertFalse(plan.created)
        self.assertEqual((ftp.dirs, ftp.files), (before_dirs, before_files))

    def test_carpeta_existente_que_solo_difiere_en_mayusculas_usa_el_nombre_fisico(self):
        ftp = ftp_with("apv2")
        plan = self.service(ftp).prepare(ORG, "APV2", [])

        self.assertEqual((plan.name, plan.created, plan.reference), ("apv2", False, "apv2/"))

    def test_duplicado_en_la_misma_organizacion_409_sin_distinguir_mayusculas(self):
        ftp = ftp_with("APV2")
        others = [{"catalogo_id": "c9", "ruta_imagenes": "APV2/"}]

        for name in ("APV2", "apv2", "Apv2"):
            with self.subTest(name=name):
                self.assertEqual(code_of(self.service(ftp).prepare, ORG, name, others)[:2], (409, "FOLDER_ALREADY_ASSIGNED"))

        self.assertEqual(ftp.connections, 0, "el duplicado se detecta antes de conectar al FTPS")

    def test_la_carpeta_base_de_los_catalogos_anteriores_cuenta_como_ocupada(self):
        # Hoy varios catalogos de una organizacion comparten <Org>/APV/ (ruta_imagenes vacia): un catalogo nuevo no puede apropiarse esa carpeta.
        ftp = ftp_with()
        others = [{"catalogo_id": "c1", "ruta_imagenes": None}]

        self.assertEqual(code_of(self.service(ftp).prepare, ORG, "APV", others)[1], "FOLDER_ALREADY_ASSIGNED")
        self.assertEqual(code_of(self.service(ftp).prepare, ORG, "apv", others)[1], "FOLDER_ALREADY_ASSIGNED")
        self.assertEqual(self.service(ftp).prepare(ORG, "Gerentes", others).reference, "Gerentes/")

    def test_la_misma_carpeta_en_otra_organizacion_no_es_duplicado(self):
        ftp = ftp_with()
        other_org = dict(ORG, ruta_ftp_base="/public_html/Fotos/Mena/APV/")
        ftp.dirs |= {"/public_html/Fotos/Mena/APV"}

        # Los ocupantes se consultan por organizacion: aqui el ocupante de DelBravo no se pasa para Mena.
        self.assertEqual(self.service(ftp).prepare(other_org, "Gerentes", []).folder.path, "/public_html/Fotos/Mena/Gerentes/")

    def test_sin_almacenamiento_configurado(self):
        ftp = ftp_with()

        self.assertEqual(code_of(self.service(ftp).prepare, dict(ORG, ruta_ftp_base=None), "Gerentes", [])[:2], (400, "STORAGE_NOT_CONFIGURED"))
        self.assertEqual(code_of(self.service(ftp).prepare, dict(ORG, ruta_ftp_base="/etc/"), "Gerentes", [])[1], "STORAGE_NOT_CONFIGURED")
        self.assertEqual(ftp.connections, 0)

    def test_nombre_invalido_no_llega_al_ftps(self):
        ftp = ftp_with()

        for name in ("..", "a/b", "a\\b", None, ""):
            with self.subTest(name=name):
                self.assertIn(code_of(self.service(ftp).prepare, ORG, name, [])[1], ("INVALID_FOLDER", "FOLDER_REQUIRED"))

        self.assertEqual(ftp.connections, 0)

    def test_fallo_del_ftps_es_un_error_generico_sin_rutas_ni_servidor(self):
        ftp = ftp_with()
        ftp.fail["mkd"] = ftplib.error_perm("550 /public_html/Fotos/DelBravo/Gerentes: cuota svgs422.serverneubox.com.mx")

        with self.assertLogs("app.services.catalog_folders", level="ERROR"):
            status, code, message = code_of(self.service(ftp).prepare, ORG, "Gerentes", [])

        self.assertEqual((status, code), (502, "FOLDER_CREATE_FAILED"))

        for private in ("550", "public_html", "serverneubox", "DelBravo", "cuota"):
            self.assertNotIn(private, message)

    def test_conexion_caida_tambien_es_generica(self):
        ftp = ftp_with()
        ftp.fail["connect"] = OSError("timed out ftp.interno.mx")

        with self.assertLogs("app.services.catalog_folders", level="ERROR"):
            status, code, message = code_of(self.service(ftp).prepare, ORG, "Gerentes", [])

        self.assertEqual((status, code), (502, "FOLDER_CREATE_FAILED"))
        self.assertNotIn("ftp.interno", message)


class Rollback(unittest.TestCase):
    def test_retira_la_carpeta_nueva_si_esta_vacia(self):
        ftp = ftp_with()
        service = cf.CatalogFolderService(ftp)
        plan = service.prepare(ORG, "Gerentes", [])
        ftp.rmd_calls = []
        original = FakeFtpRmd.install(ftp)

        self.assertTrue(service.rollback(plan))
        self.assertNotIn(f"{ROOT}/Gerentes", ftp.dirs)
        FakeFtpRmd.uninstall(original)

    def test_no_retira_una_carpeta_que_ya_no_esta_vacia(self):
        ftp = ftp_with()
        service = cf.CatalogFolderService(ftp)
        plan = service.prepare(ORG, "Gerentes", [])
        ftp.files[f"{ROOT}/Gerentes/Juan.webp"] = b"x"
        original = FakeFtpRmd.install(ftp)

        with self.assertLogs("app.services.catalog_folders", level="WARNING"):
            self.assertFalse(service.rollback(plan))

        self.assertIn(f"{ROOT}/Gerentes", ftp.dirs)
        self.assertEqual(ftp.files[f"{ROOT}/Gerentes/Juan.webp"], b"x")
        FakeFtpRmd.uninstall(original)

    def test_nunca_toca_una_carpeta_preexistente(self):
        ftp = ftp_with("Gerentes")
        service = cf.CatalogFolderService(ftp)
        plan = service.prepare(ORG, "Gerentes", [])
        before = (set(ftp.dirs), dict(ftp.files))
        connections = ftp.connections

        self.assertFalse(service.rollback(plan))
        self.assertEqual((ftp.dirs, ftp.files), before)
        self.assertEqual(ftp.connections, connections, "ni siquiera se conecta")

    def test_si_la_compensacion_falla_solo_se_registra(self):
        ftp = ftp_with()
        service = cf.CatalogFolderService(ftp)
        plan = service.prepare(ORG, "Gerentes", [])
        ftp.fail["connect"] = OSError("sin red")

        with self.assertLogs("app.services.catalog_folders", level="WARNING") as logs:
            self.assertFalse(service.rollback(plan))

        self.assertNotIn("public_html", " ".join(record.getMessage() for record in logs.records))


class FakeFtpRmd:
    """FakeFtp no implementa RMD: se le agrega para estas pruebas, sin tocar el modulo compartido."""

    @staticmethod
    def install(service):
        from test_org_branding import FakeFtp

        original = getattr(FakeFtp, "rmd", None)

        def rmd(self, name):
            path = f"{self.cwdp.rstrip('/')}/{name}"
            assert not any(p.startswith(path + "/") for p in self.service.files), "RMD sobre una carpeta con archivos"
            self.service.dirs.discard(path)

        FakeFtp.rmd = rmd

        return original

    @staticmethod
    def uninstall(original):
        from test_org_branding import FakeFtp

        if original is None:
            del FakeFtp.rmd
        else:
            FakeFtp.rmd = original


# --- alta del catalogo -------------------------------------------------------------------------------------------------------------------

class FakeJob:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def result(self):
        return self.rows


class CatalogClient:
    """BigQuery falso: registra los INSERT y puede fallar al insertar."""

    def __init__(self, image_catalogs=(), fail_insert=False):
        self.inserts = []
        self.image_catalogs = list(image_catalogs)
        self.fail_insert = fail_insert

    def query(self, sql, job_config=None):
        scripted = identity_script.execute(self.query, sql, job_config)

        if scripted is not identity_script.NOT_SCRIPT:
            return scripted
        text = " ".join(sql.split())

        if text.startswith("INSERT INTO") and "catalogos`" in text and "catalogos_campos" not in text:
            if self.fail_insert:
                raise RuntimeError("BigQuery no disponible: base-maestra-gn")

            self.inserts.append({p.name: p.value for p in job_config.query_parameters})

            return FakeJob()

        if "permite_imagenes = TRUE" in text:
            return FakeJob([SimpleNamespace(items=lambda row=row: row.items()) for row in self.image_catalogs])

        return FakeJob()

    def get_table(self, table_ref):
        from google.api_core.exceptions import NotFound

        raise NotFound(table_ref)


class CreateCatalog(unittest.TestCase):
    def setUp(self):
        legacy_dataset_resolution(self)
        self.ftp = ftp_with()
        self.client = CatalogClient()
        self.fields = []
        self.service = cf.CatalogFolderService(self.ftp)

        for patcher in (
            mock.patch.object(catalog_service, "get_organization", lambda org: dict(ORG, proyecto_bigquery="p", dataset_catalogos="d")),
            mock.patch.object(cs_mod.bigquery_service, "client", self.client),
            mock.patch.object(catalog_service, "create_catalog_field", lambda **kw: self.fields.append(kw) or {"status": "ok"}),
            mock.patch.object(cs_mod, "catalog_folder_service", self.service),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, **kwargs):
        defaults = dict(organization_id=A, nombre="Gerentes", descripcion="", tabla_bigquery="gerentes", user="u")
        defaults.update(kwargs)

        return catalog_service.create_catalog(**defaults)

    def test_sin_imagenes_no_se_crea_ninguna_carpeta(self):
        self.create(permite_imagenes=False)

        self.assertEqual(self.ftp.connections, 0)
        self.assertEqual(len(self.client.inserts), 1)
        self.assertIsNone(self.client.inserts[0]["ruta_imagenes"])
        self.assertIsNone(self.client.inserts[0]["url_publica_imagenes"])

    def test_sin_imagenes_una_carpeta_enviada_se_ignora(self):
        self.create(permite_imagenes=False, carpeta_imagenes="../../etc")

        self.assertEqual(self.ftp.connections, 0)
        self.assertIsNone(self.client.inserts[0]["ruta_imagenes"])

    def test_con_imagenes_exige_la_carpeta_y_no_escribe_nada(self):
        for value in (None, ""):
            self.assertEqual(code_of(self.create, permite_imagenes=True, carpeta_imagenes=value)[:2], (400, "FOLDER_REQUIRED"))

        self.assertEqual(self.client.inserts, [])
        self.assertEqual(self.ftp.connections, 0)

    def test_con_imagenes_crea_la_carpeta_y_guarda_la_referencia_relativa(self):
        self.create(permite_imagenes=True, campo_nombre_imagen="APV_IMG", carpeta_imagenes="Gerentes generales")

        self.assertIn(f"{ROOT}/Gerentes generales", self.ftp.dirs)
        self.assertEqual(self.client.inserts[0]["ruta_imagenes"], "Gerentes generales/")

        for private in ("public_html", "ftp", "serverneubox", ROOT):
            self.assertNotIn(private, self.client.inserts[0]["ruta_imagenes"])

    def test_carpeta_peligrosa_se_rechaza_sin_ftps_ni_bigquery(self):
        for name in ("..", "../x", "a/b", "a\\b", "/public_html/Fotos/x", "a:b"):
            with self.subTest(name=name):
                self.assertEqual(code_of(self.create, permite_imagenes=True, carpeta_imagenes=name)[1], "INVALID_FOLDER")

        self.assertEqual(self.ftp.connections, 0)
        self.assertEqual(self.client.inserts, [])

    def test_carpeta_duplicada_409_y_no_se_registra_el_catalogo(self):
        self.client.image_catalogs = [{"catalogo_id": "c9", "ruta_imagenes": "Gerentes/"}]

        self.assertEqual(code_of(self.create, permite_imagenes=True, carpeta_imagenes="GERENTES")[:2], (409, "FOLDER_ALREADY_ASSIGNED"))
        self.assertEqual(self.client.inserts, [])
        self.assertNotIn(f"{ROOT}/GERENTES", self.ftp.dirs)

    def test_fallo_del_ftps_el_catalogo_no_queda_mal_configurado(self):
        self.ftp.fail["mkd"] = ftplib.error_perm("550 /public_html/Fotos/DelBravo/Gerentes")

        with self.assertLogs("app.services.catalog_folders", level="ERROR"):
            self.assertEqual(code_of(self.create, permite_imagenes=True, carpeta_imagenes="Gerentes")[:2], (502, "FOLDER_CREATE_FAILED"))

        self.assertEqual(self.client.inserts, [])
        self.assertEqual(self.fields, [])

    def test_si_bigquery_falla_despues_de_crear_la_carpeta_se_retira_la_carpeta_vacia(self):
        self.client.fail_insert = True
        original = FakeFtpRmd.install(self.ftp)

        with self.assertRaises(RuntimeError):
            self.create(permite_imagenes=True, carpeta_imagenes="Gerentes")

        FakeFtpRmd.uninstall(original)
        self.assertNotIn(f"{ROOT}/Gerentes", self.ftp.dirs)
        self.assertEqual(self.client.inserts, [])

    def test_si_bigquery_falla_con_una_carpeta_preexistente_no_se_toca(self):
        self.ftp.dirs.add(f"{ROOT}/Gerentes")
        self.ftp.files[f"{ROOT}/Gerentes/Juan.webp"] = b"x"
        self.client.fail_insert = True

        with self.assertRaises(RuntimeError):
            self.create(permite_imagenes=True, carpeta_imagenes="Gerentes")

        self.assertIn(f"{ROOT}/Gerentes", self.ftp.dirs)
        self.assertEqual(self.ftp.files[f"{ROOT}/Gerentes/Juan.webp"], b"x")

    def test_la_importacion_desde_archivo_pasa_la_carpeta_al_alta(self):
        captured = {}

        def fake_create(**kwargs):
            captured.update(kwargs)

            raise RuntimeError("detener aqui")

        with mock.patch.object(import_mod.catalog_service, "create_catalog", fake_create):
            with self.assertRaises(RuntimeError):
                import_mod.catalog_import_service.import_from_file(
                    organization_id=A, nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=True, campo_nombre_imagen=None,
                    filename="d.csv", content=b"NOMBRE\nAna\n", user="u", carpeta_imagenes="Gerentes generales")

        self.assertEqual(captured["carpeta_imagenes"], "Gerentes generales")


# --- subidas: cada catalogo, su carpeta ---------------------------------------------------------------------------------------------

class UploadRouting(unittest.TestCase):
    def test_cada_catalogo_sube_a_su_propia_carpeta_y_nunca_se_mezclan(self):
        ftp = ftp_with("APV", "Gerentes", "Gerentes generales")
        catalog_a = {"catalogo_id": "cA", "ruta_imagenes": "APV/"}
        catalog_b = {"catalogo_id": "cB", "ruta_imagenes": "Gerentes/"}
        catalog_c = {"catalogo_id": "cC", "ruta_imagenes": "Gerentes generales/"}

        for catalog, filename in ((catalog_a, "Pedro_Lopez.webp"), (catalog_b, "Juan_Perez.webp"), (catalog_c, "Ana_Diaz.webp")):
            folder = cf.images_folder(ORG, catalog)
            ftp.upload_image(folder, filename, filename.encode())

        self.assertEqual(
            sorted(ftp.files),
            [f"{ROOT}/APV/Pedro_Lopez.webp", f"{ROOT}/Gerentes generales/Ana_Diaz.webp", f"{ROOT}/Gerentes/Juan_Perez.webp"],
        )

    def test_los_puntos_de_subida_y_consulta_resuelven_la_carpeta_por_catalogo(self):
        import inspect

        from app.routes import images as images_routes
        from app.services import image_cleanup_service as cleanup

        for module in (images_routes, cleanup, catalogs_routes):
            source = inspect.getsource(module)

            self.assertIn("images_folder(organization, catalog)", source, module.__name__)
            self.assertNotIn('resolve_folder(\n            organization["ruta_ftp_base"],', source, module.__name__)

    def test_las_imagenes_de_un_catalogo_no_se_buscan_en_la_carpeta_de_otro(self):
        ftp = ftp_with("APV", "Gerentes")
        ftp.files[f"{ROOT}/APV/Pedro.webp"] = b"x"

        self.assertTrue(ftp.file_exists(cf.images_folder(ORG, {"ruta_imagenes": "APV/"}), "Pedro.webp"))
        self.assertFalse(ftp.file_exists(cf.images_folder(ORG, {"ruta_imagenes": "Gerentes/"}), "Pedro.webp"))


# --- HTTP: permisos y metadata ---------------------------------------------------------------------------------------------------------

class CreateCatalogHttp(unittest.TestCase):
    def setUp(self):
        self.actor = SUPER
        self.calls = []
        app.dependency_overrides[get_current_user] = lambda: self.actor
        rl.rate_limiter.reset()

        def fake_create(**kwargs):
            self.calls.append(kwargs)

            return {"status": "ok", "catalogo_id": "cNuevo"}

        for patcher in (
            mock.patch.object(catalogs_routes.catalog_service, "create_catalog", fake_create),
            mock.patch.object(audit_service, "event", lambda *a, **k: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def post(self, actor, org=A, **extra):
        self.actor = actor
        rl.rate_limiter.reset()
        body = {"organizacion_id": org, "nombre": "Gerentes", "tabla_bigquery": "gerentes", "permite_imagenes": True, **extra}

        status, _, payload = asyncio.run(arequest("POST", "/catalogs", headers=[("content-type", "application/json")], body=json.dumps(body).encode()))

        return status, json.loads(payload or b"null")

    def test_solo_admin_de_la_organizacion_y_super_admin_pueden_configurar_la_carpeta(self):
        for label, actor, expected in (("ADMIN", ADMIN_A, 200), ("SUPER_ADMIN", SUPER, 200), ("VIEWER", VIEWER, 403), ("EDITOR", EDITOR, 403),
                                       ("ADMIN otra org", ADMIN_B, 403), ("sin rol", NOBODY, 403)):
            with self.subTest(label):
                self.calls.clear()
                status, _ = self.post(actor, carpeta_imagenes="Gerentes generales")

                self.assertEqual(status, expected)
                self.assertEqual(len(self.calls), 1 if expected == 200 else 0)

    def test_el_nombre_de_la_carpeta_llega_tal_cual_al_servicio_que_lo_valida(self):
        self.post(ADMIN_A, carpeta_imagenes="Gerentes generales")

        self.assertEqual(self.calls[0]["carpeta_imagenes"], "Gerentes generales")

    def test_la_carpeta_es_un_nombre_no_una_ruta(self):
        source = open(catalogs_routes.__file__, encoding="utf-8").read()

        self.assertIn('carpeta_imagenes=data.get("carpeta_imagenes")', source)
        self.assertNotIn('data.get("ruta_imagenes")', source)
        self.assertNotIn('data["ruta_imagenes"]', source)

    def test_la_respuesta_de_alta_no_incluye_rutas_ftp(self):
        status, payload = self.post(ADMIN_A, carpeta_imagenes="Gerentes")

        self.assertEqual(status, 200)

        for private in ("public_html", "ruta_imagenes", "ruta_ftp"):
            self.assertNotIn(private, json.dumps(payload))


class MetadataVisibility(unittest.TestCase):
    def test_viewer_y_editor_no_reciben_carpeta_url_ni_permite_imagenes(self):
        from app.services import visibility as vis

        catalog = {"catalogo_id": "c1", "organizacion_id": A, "nombre": "Gerentes", "descripcion": "", "campo_nombre_imagen": "FOTO", "activo": True,
                   "permite_imagenes": True, "ruta_imagenes": "Gerentes/", "url_publica_imagenes": "https://x/Gerentes/", "storage_id": "s"}

        for actor in (VIEWER, EDITOR):
            payload = vis.serialize_catalog(actor, dict(catalog))

            for key in ("ruta_imagenes", "url_publica_imagenes", "permite_imagenes", "storage_id"):
                self.assertNotIn(key, payload, key)

        for actor in (ADMIN_A, SUPER):
            payload = vis.serialize_catalog(actor, dict(catalog))

            for key in ("ruta_imagenes", "url_publica_imagenes", "permite_imagenes"):
                self.assertIn(key, payload, key)

            self.assertNotIn("storage_id", payload)


class Sources(unittest.TestCase):
    def test_no_hay_codigo_ftp_paralelo_ni_credenciales(self):
        import inspect

        source = inspect.getsource(cf)

        for forbidden in ("FTP_TLS(", "ftplib", "settings.ftp_", "FTP(", "password", "login("):
            self.assertNotIn(forbidden, source)

    def test_la_documentacion_existe_y_cubre_la_regla(self):
        from pathlib import Path

        text = (Path(__file__).resolve().parents[2] / "docs" / "carpetas-imagenes-catalogo.md").read_text(encoding="utf-8")

        for needle in ("Gerentes generales", "ruta_imagenes", "409", "case-insensitive", "No se borra", "Catálogos existentes", "Acentos"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
