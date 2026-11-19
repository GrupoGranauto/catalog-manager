"""Tipo de catalogo `tipo_catalogo` (Soporte para catalogos normales y de objetivos, Paso A): validacion, creacion, lectura compatible, visibilidad, importacion solo normal e
inmutabilidad. Sin red. Los requisitos minimos de objetivos (STRING + DATE + NUMERIC) NO existen todavia (Paso B/C) y aqui se comprueba que NO se aplican.

    python -m unittest discover -s tests -p "test_catalog_type.py" -v
"""

import identity_script
import asyncio
import inspect
import re
import unittest
from unittest import mock
from dataset_stub import legacy_dataset_resolution

from fastapi import HTTPException

from test_catalog_image_folders import A, CatalogClient, ORG, cs_mod, ftp_with
from test_import_security import BytesUpload, csv_bytes, user

from app.main import app
from app.routes import catalogs as catalogs_routes
from app.services import catalog_folders as cf
from app.services import catalog_import_service as import_mod
from app.services import catalog_type as ct
from app.services import visibility as vis
from app.services.catalog_service import catalog_service


def rejection(func, *args, **kwargs):
    try:
        func(*args, **kwargs)
    except HTTPException as error:
        return error

    raise AssertionError("no se lanzo HTTPException")


# --- modulo puro -------------------------------------------------------------------------------------------------------------------------

class Validation(unittest.TestCase):
    def test_los_valores_validos_son_exactamente_dos_en_minusculas(self):
        self.assertEqual(ct.CATALOG_TYPES, ("normal", "objetivos"))
        self.assertEqual(ct.DEFAULT_CATALOG_TYPE, "normal")

    def test_ausente_es_normal_clientes_anteriores(self):
        self.assertEqual(ct.validate_catalog_type(None), "normal")

    def test_validos_incluida_la_variacion_de_mayusculas_y_espacios(self):
        for value, expected in (("normal", "normal"), ("objetivos", "objetivos"), ("Objetivos", "objetivos"), (" NORMAL ", "normal")):
            with self.subTest(value=value):
                self.assertEqual(ct.validate_catalog_type(value), expected)

    def test_cualquier_otro_valor_es_catalog_type_invalid_400_con_codigo_y_mensaje(self):
        for value in ("", "  ", "objetivo", "targets", "normal;", "normal objetivos", 1, True, 0, [], {}, ["normal"], b"normal"):
            with self.subTest(value=repr(value)):
                error = rejection(ct.validate_catalog_type, value)

                self.assertEqual(error.status_code, 400)
                self.assertEqual(error.detail, {"code": "CATALOG_TYPE_INVALID", "message": ct.MSG_CATALOG_TYPE_INVALID})
                self.assertEqual(error.code, "CATALOG_TYPE_INVALID")

    def test_tipo_efectivo_metadata_anterior_nula_o_ausente_es_normal(self):
        for row in (None, {}, {"tipo_catalogo": None}, {"tipo_catalogo": ""}, {"tipo_catalogo": "otro"}, {"tipo_catalogo": 5}, {"tipo_catalogo": "normal"}):
            with self.subTest(row=row):
                self.assertEqual(ct.effective_catalog_type(row), "normal")

        self.assertEqual(ct.effective_catalog_type({"tipo_catalogo": "objetivos"}), "objetivos")
        self.assertTrue(ct.is_objectives({"tipo_catalogo": "objetivos"}))
        self.assertFalse(ct.is_objectives({"tipo_catalogo": None}))

    def test_objetivos_con_imagenes_se_rechaza_normal_con_imagenes_no(self):
        error = rejection(ct.validate_creation, "objetivos", True)

        self.assertEqual((error.status_code, error.detail["code"]), (400, "OBJECTIVE_IMAGES_NOT_ALLOWED"))
        self.assertEqual(ct.validate_creation("objetivos", False), "objetivos")
        self.assertEqual(ct.validate_creation("normal", True), "normal")
        self.assertEqual(ct.validate_creation(None, True), "normal")

    def test_importar_solo_normal(self):
        self.assertEqual(ct.validate_import_type(None), "normal")
        self.assertEqual(ct.validate_import_type("normal"), "normal")
        self.assertEqual(rejection(ct.validate_import_type, "objetivos").detail["code"], "CATALOG_TYPE_IMPORT_NOT_SUPPORTED")
        self.assertEqual(rejection(ct.validate_import_type, "xyz").detail["code"], "CATALOG_TYPE_INVALID")


# --- crear catalogo ----------------------------------------------------------------------------------------------------------------------

class CreateCatalog(unittest.TestCase):
    def setUp(self):
        legacy_dataset_resolution(self)
        self.ftp = ftp_with()
        self.client = CatalogClient()
        self.fields = []
        self.organization_calls = 0

        def organization(org):
            self.organization_calls += 1

            return dict(ORG, proyecto_bigquery="p", dataset_catalogos="d")

        for patcher in (
            mock.patch.object(catalog_service, "get_organization", organization),
            mock.patch.object(cs_mod.bigquery_service, "client", self.client),
            mock.patch.object(catalog_service, "create_catalog_field", lambda **kw: self.fields.append(kw) or {"status": "ok"}),
            mock.patch.object(cs_mod, "catalog_folder_service", cf.CatalogFolderService(self.ftp)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, **kwargs):
        defaults = dict(organization_id=A, nombre="Objetivos", descripcion="", tabla_bigquery="objetivos", user="u")
        defaults.update(kwargs)

        return catalog_service.create_catalog(**defaults)

    def test_sin_tipo_request_anterior_se_guarda_como_normal(self):
        result = self.create()

        self.assertEqual(self.client.inserts[0]["tipo_catalogo"], "normal")
        self.assertEqual(result["tipo_catalogo"], "normal")

    def test_normal_explicito(self):
        self.assertEqual(self.create(tipo_catalogo="normal")["tipo_catalogo"], "normal")
        self.assertEqual(self.client.inserts[0]["tipo_catalogo"], "normal")

    def test_objetivos_se_crea_vacio_sin_campos_ni_imagenes_ni_ftp(self):
        result = self.create(tipo_catalogo="objetivos")

        self.assertEqual(result["tipo_catalogo"], "objetivos")
        self.assertEqual(self.client.inserts[0]["tipo_catalogo"], "objetivos")
        self.assertEqual(self.fields, [], "cero campos automaticos (STRING/DATE/NUMERIC o imagen)")
        self.assertFalse(result["campo_nombre_imagen_creado"])
        self.assertFalse(result["campo_imagen_creado"])
        self.assertEqual(self.ftp.connections, 0)
        self.assertFalse(self.client.inserts[0]["permite_imagenes"])

    def test_la_fila_de_control_se_crea_tambien_para_objetivos(self):
        statements = []
        original = self.client.query

        def spy(sql, job_config=None):
            statements.append(" ".join(sql.split()))

            return original(sql, job_config)

        self.client.query = spy
        self.create(tipo_catalogo="objetivos")

        self.assertTrue(any("catalog_field_structure_control" in text and text.startswith("INSERT INTO") for text in statements))

    def test_tipo_invalido_se_rechaza_antes_de_cualquier_recurso(self):
        for value in ("otro", "", 3, ["normal"]):
            with self.subTest(value=repr(value)):
                self.assertEqual(rejection(self.create, tipo_catalogo=value).detail["code"], "CATALOG_TYPE_INVALID")

        self.assertEqual(self.client.inserts, [])
        self.assertEqual(self.organization_calls, 0, "ni siquiera se consulta la organizacion")
        self.assertEqual(self.ftp.connections, 0)
        self.assertEqual(self.fields, [])

    def test_objetivos_con_imagenes_se_rechaza_sin_estado_parcial(self):
        error = rejection(self.create, tipo_catalogo="objetivos", permite_imagenes=True, carpeta_imagenes="Obj", campo_nombre_imagen="IMG")

        self.assertEqual((error.status_code, error.detail["code"]), (400, "OBJECTIVE_IMAGES_NOT_ALLOWED"))
        self.assertEqual(self.client.inserts, [], "ningun catalogo")
        self.assertEqual(self.fields, [], "ningun campo")
        self.assertEqual(self.ftp.connections, 0, "ninguna carpeta en el FTPS")
        self.assertEqual(self.organization_calls, 0)

    def test_normal_con_imagenes_mantiene_el_comportamiento_actual(self):
        result = self.create(tipo_catalogo="normal", permite_imagenes=True, carpeta_imagenes="Gerentes", campo_nombre_imagen="APV_IMG")

        self.assertEqual(result["tipo_catalogo"], "normal")
        self.assertTrue(self.client.inserts[0]["permite_imagenes"])
        self.assertEqual(self.client.inserts[0]["ruta_imagenes"], "Gerentes/")
        self.assertTrue(result["campo_nombre_imagen_creado"])
        self.assertTrue(result["campo_imagen_creado"])
        self.assertEqual([field["tipo"] for field in self.fields], ["STRING", "IMAGEN"])

    def test_sin_tipo_con_imagenes_sigue_siendo_normal_con_sus_campos(self):
        self.create(permite_imagenes=True, carpeta_imagenes="Gerentes")

        self.assertEqual(self.client.inserts[0]["tipo_catalogo"], "normal")
        self.assertEqual([field["tipo"] for field in self.fields], ["IMAGEN"])

    def test_el_insert_escribe_la_columna_y_solo_con_parametros(self):
        source = inspect.getsource(cs_mod.CatalogService.create_catalog)

        self.assertIn("@tipo_catalogo", source)
        self.assertNotRegex(source, r"f[\"'][^\"']*\{tipo_catalogo\}")


class CreateRoute(unittest.TestCase):
    def setUp(self):
        self.created = []
        self.events = []

        def create(**kwargs):
            self.created.append(kwargs)

            return {"status": "ok", "catalogo_id": "c9", "tipo_catalogo": ct.validate_creation(kwargs.get("tipo_catalogo"), kwargs.get("permite_imagenes"))}

        for patcher in (
            mock.patch.object(catalog_service, "create_catalog", create),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda *a, **kw: self.events.append(kw)),
            mock.patch.object(catalogs_routes, "authorize_organization", lambda *a, **kw: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, **data):
        return catalogs_routes.create_catalog(data={"organizacion_id": "orgA", "nombre": "N", "tabla_bigquery": "t", **data}, current_user=user("ADMIN"))

    def test_el_request_anterior_sin_tipo_pasa_none_y_queda_normal(self):
        result = self.post()

        self.assertIsNone(self.created[0]["tipo_catalogo"])
        self.assertEqual(result["tipo_catalogo"], "normal")

    def test_el_tipo_llega_al_servicio_y_a_la_auditoria(self):
        self.post(tipo_catalogo="objetivos")

        self.assertEqual(self.created[0]["tipo_catalogo"], "objetivos")
        self.assertEqual(self.events[0]["metadata"]["tipo_catalogo"], "objetivos")

    def test_tipo_invalido_o_objetivos_con_imagenes_es_400_con_codigo(self):
        self.assertEqual(rejection(self.post, tipo_catalogo="x").detail["code"], "CATALOG_TYPE_INVALID")
        self.assertEqual(rejection(self.post, tipo_catalogo="objetivos", permite_imagenes=True).detail["code"], "OBJECTIVE_IMAGES_NOT_ALLOWED")
        self.assertEqual(self.events, [])


# --- lectura compatible ---------------------------------------------------------------------------------------------------------------------

class Reading(unittest.TestCase):
    def test_las_consultas_de_lectura_normalizan_con_coalesce(self):
        for method in ("get_catalog", "get_catalogs"):
            with self.subTest(method=method):
                source = inspect.getsource(getattr(cs_mod.CatalogService, method))

                if method == "get_catalog":
                    source = cs_mod.CatalogService._CATALOG_COLUMNS          # PERF-3: la lista de columnas de la lectura unica del catalogo

                self.assertRegex(source, r"COALESCE\((c\.)?tipo_catalogo, 'normal'\) AS tipo_catalogo")

    def test_select_star_de_cualquier_estado_aplica_el_tipo_efectivo(self):
        class Client:
            def __init__(self, row):
                self.row = row

            def query(self, sql, job_config=None):
                scripted = identity_script.execute(self.query, sql, job_config)

                if scripted is not identity_script.NOT_SCRIPT:
                    return scripted
                return mock.Mock(result=lambda: [mock.Mock(items=lambda: self.row.items())] if self.row else [])

        for stored, expected in ((None, "normal"), ("normal", "normal"), ("objetivos", "objetivos")):
            with self.subTest(stored=stored), mock.patch.object(cs_mod.bigquery_service, "client", Client({"catalogo_id": "c1", "tipo_catalogo": stored})):
                self.assertEqual(catalog_service.get_catalog_any_status("c1")["tipo_catalogo"], expected)

        with mock.patch.object(cs_mod.bigquery_service, "client", Client({"catalogo_id": "c1"})):                 # metadata anterior: la clave ni siquiera existe
            self.assertEqual(catalog_service.get_catalog_any_status("c1")["tipo_catalogo"], "normal")

        with mock.patch.object(cs_mod.bigquery_service, "client", Client(None)):
            self.assertIsNone(catalog_service.get_catalog_any_status("c1"))


class Visibility(unittest.TestCase):
    RAW = {"catalogo_id": "c1", "organizacion_id": "orgA", "nombre": "N", "descripcion": "", "campo_nombre_imagen": None, "activo": True, "fecha_creacion": "x", "fecha_actualizacion": "y",
           "tipo_catalogo": "objetivos", "permite_imagenes": False, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t", "storage_id": "s", "ruta_imagenes": "r",
           "url_publica_imagenes": "u", "borrado_solicitado": False, "borrado_solicitado_por": None}

    def test_tipo_catalogo_es_metadata_funcional_para_todos_los_roles(self):
        self.assertIn("tipo_catalogo", vis.CATALOG_FUNCTIONAL)
        self.assertNotIn("tipo_catalogo", vis.CATALOG_ADMIN_TECHNICAL)
        self.assertNotIn("tipo_catalogo", vis.CATALOG_INTERNAL_ONLY)

    def test_viewer_editor_admin_y_super_admin_lo_reciben_y_no_ven_mas_infraestructura(self):
        cases = {
            "VIEWER": user("VIEWER"), "EDITOR": user("EDITOR"), "ADMIN": user("ADMIN"), "SUPER_ADMIN": user(None, super_admin=True),
        }

        for role, current_user in cases.items():
            with self.subTest(role=role):
                payload = vis.serialize_catalog(current_user, dict(self.RAW))

                self.assertEqual(payload["tipo_catalogo"], "objetivos")
                self.assertNotIn("storage_id", payload)

                if role in ("VIEWER", "EDITOR"):
                    for technical in vis.CATALOG_ADMIN_TECHNICAL:
                        self.assertNotIn(technical, payload)

    def test_un_catalogo_normal_o_anterior_conserva_su_contrato(self):
        old = {key: value for key, value in self.RAW.items() if key != "tipo_catalogo"}

        self.assertNotIn("tipo_catalogo", vis.serialize_catalog(user("VIEWER"), old))
        self.assertEqual(vis.serialize_catalog(user("VIEWER"), dict(self.RAW, tipo_catalogo="normal"))["tipo_catalogo"], "normal")


# --- importacion: solo normal -------------------------------------------------------------------------------------------------------------

class Import(unittest.TestCase):
    def setUp(self):
        self.imports = []

        for patcher in (
            mock.patch.object(import_mod.catalog_import_service, "import_from_file", lambda **kw: self.imports.append(kw) or {"catalogo_id": "c9", "campos_creados": [], "registros_insertados": 0}),
            mock.patch.object(catalogs_routes, "authorize_organization", lambda *a, **kw: None),
            mock.patch.object(catalogs_routes.audit_service, "event", lambda *a, **kw: None),
            mock.patch.object(catalogs_routes, "audit_operation_error", lambda *a, **kw: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)


    def route(self, **extra):
        return asyncio.run(catalogs_routes.import_catalog_from_file(
            organization_id="orgA", nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=False, campo_nombre_imagen=None, carpeta_imagenes=None,
            tipo_catalogo=extra.get("tipo_catalogo"), field_types=None, file=BytesUpload(csv_bytes([["A"], [1]]), "a.csv"), current_user=user("ADMIN")))

    def test_la_importacion_existente_sigue_funcionando_sin_tipo(self):
        self.route()

        self.assertEqual(len(self.imports), 1)

    def test_normal_explicito_o_vacio_se_acepta(self):
        for value in ("normal", "", None):
            with self.subTest(value=value):
                self.route(tipo_catalogo=value)

        self.assertEqual(len(self.imports), 3)

    def test_objetivos_se_rechaza_de_forma_explicita_antes_de_leer_nada(self):
        error = rejection(self.route, tipo_catalogo="objetivos")

        self.assertEqual((error.status_code, error.detail["code"]), (400, "CATALOG_TYPE_IMPORT_NOT_SUPPORTED"))
        self.assertEqual(self.imports, [])

    def test_valor_invalido_es_catalog_type_invalid(self):
        self.assertEqual(rejection(self.route, tipo_catalogo="x").detail["code"], "CATALOG_TYPE_INVALID")
        self.assertEqual(self.imports, [])

    def test_la_firma_del_servicio_de_importacion_no_acepta_tipo(self):
        self.assertNotIn("tipo_catalogo", inspect.signature(import_mod.CatalogImportService.import_from_file).parameters)


class ImportService(unittest.TestCase):
    def test_el_servicio_de_importacion_fija_normal_de_forma_explicita(self):
        created = []

        def fake_create(**kwargs):
            created.append(kwargs)

            return {"catalogo_id": "c9", "campo_nombre_imagen_creado": False}

        with mock.patch.object(import_mod.catalog_service, "create_catalog", fake_create),              mock.patch.object(import_mod.catalog_service, "get_catalog_fields", lambda cid: []),              mock.patch.object(import_mod.catalog_service, "create_catalog_field", lambda **kw: {"status": "ok"}):
            try:
                import_mod.catalog_import_service.import_from_file(
                    organization_id="orgA", nombre="N", descripcion="", tabla_bigquery="t", permite_imagenes=False, campo_nombre_imagen=None,
                    filename="a.csv", content=csv_bytes([["A"], [1]]), user="u")
            except Exception:                           # lo que ocurre despues de crear el catalogo (tabla, registros) no es parte de esta prueba
                pass

        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["tipo_catalogo"], "normal")
        self.assertFalse(created[0]["create_image_field"])


# --- inmutabilidad -------------------------------------------------------------------------------------------------------------------------

class Immutable(unittest.TestCase):
    """`tipo_catalogo` is immutable after catalog creation in v1: ningun camino lo modifica."""

    def test_ninguna_ruta_actualiza_el_catalogo(self):
        for route in app.routes:
            path = getattr(route, "path", "")
            methods = getattr(route, "methods", set()) or set()

            if re.fullmatch(r"/catalogs/\{catalog_id\}", path):
                self.assertFalse(methods & {"PUT", "PATCH", "POST"}, f"{path} {methods}")

    def test_ninguna_ruta_menciona_cambiar_el_tipo_de_catalogo(self):
        for route in app.routes:
            self.assertNotIn("catalog-type", getattr(route, "path", ""))
            self.assertNotIn("tipo_catalogo", getattr(route, "path", ""))

    def test_el_servicio_solo_escribe_tipo_catalogo_en_el_insert_de_creacion(self):
        source = inspect.getsource(cs_mod)
        updates = re.findall(r"UPDATE\s+`[^`]*catalogos`(.*?)(?:WHERE|\"\"\")", source, flags=re.DOTALL | re.IGNORECASE)

        for body in updates:
            self.assertNotIn("tipo_catalogo", body)

        self.assertEqual(len(re.findall(r"@tipo_catalogo", source)), 1)

    def test_el_put_de_campos_y_su_cuerpo_no_aceptan_tipo_catalogo(self):
        self.assertNotIn("tipo_catalogo", inspect.getsource(catalogs_routes.update_catalog_field))
        self.assertNotIn("tipo_catalogo", inspect.signature(cs_mod.CatalogService.update_catalog_field).parameters)


# --- la regla de requisitos vive en objective_integrity, no en catalog_type ---------------------------------------------------------------------

class SingleSourceOfTruth(unittest.TestCase):
    def test_catalog_type_no_decide_requisitos(self):
        self.assertFalse(hasattr(ct, "check_field_removal"))
        self.assertNotIn("REQUIRED_TYPES", inspect.getsource(ct))

    def test_el_servicio_usa_la_integridad_de_objetivos_solo_a_traves_de_objective_rules(self):
        source = inspect.getsource(cs_mod)

        self.assertIn("objective_rules", source)
        self.assertNotRegex(source, r"import[^\n]*objective_integrity", "la regla no se duplica en el servicio: se usa objective_rules (que llama a objective_integrity)")
        self.assertNotIn("objective_integrity.", source)


if __name__ == "__main__":
    unittest.main()
