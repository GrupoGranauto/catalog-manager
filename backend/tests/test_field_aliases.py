"""VIEWER y EDITOR nunca reciben ni envian nombres fisicos de columna: viajan alias opacos (`c_<campo_id>`) y el backend traduce en las dos direcciones.
ADMIN y SUPER_ADMIN conservan los nombres reales. Se prueba el JSON de las respuestas y lo que llega al servicio.

    python -m unittest discover -s tests -p "test_field_aliases.py" -v
"""

import asyncio
import json
import unittest
from unittest import mock

from fastapi import HTTPException

from test_authorization import arequest
from test_infrastructure_visibility import ADMIN_A, EDITOR, SUPER, VIEWER, FakeCatalogs, HttpCase

from app.services import field_names as fn

FIELDS = [
    {"campo_id": "aaaa-1111", "catalogo_id": "c1", "nombre_campo": "NUM_EMPLEADO", "etiqueta": "Número de empleado", "tipo": "STRING", "obligatorio": True, "orden": 1, "activo": True},
    {"campo_id": "bbbb-2222", "catalogo_id": "c1", "nombre_campo": "ESTATUS", "etiqueta": "Estatus", "tipo": "BOOL", "obligatorio": False, "orden": 2, "activo": True},
    {"campo_id": "cccc-3333", "catalogo_id": "c1", "nombre_campo": "FOTO", "etiqueta": "Foto", "tipo": "IMAGEN", "obligatorio": False, "orden": 3, "activo": True,
     "descripcion": "Foto de credencial"},
]
ALIAS = {"NUM_EMPLEADO": "c_aaaa1111", "ESTATUS": "c_bbbb2222", "FOTO": "c_cccc3333"}


class Service(FakeCatalogs):
    def __init__(self):
        super().__init__()
        self.page_calls = []
        self.created = []
        self.updated = []

    def get_catalog_fields(self, catalog_id):
        return [dict(field) for field in FIELDS]

    def list_records_page(self, catalog_id, **kwargs):
        self.page_calls.append(kwargs)

        return {"total": 1, "total_unfiltered": 1, "limit": 50, "offset": 0, "data": [{"registro_id": "r1", "NUM_EMPLEADO": "7", "ESTATUS": True, "_ref_NUM_EMPLEADO_estado": "ok"}]}

    def get_organization(self, organization_id):
        return {"organizacion_id": organization_id, "ruta_ftp_base": None}

    def get_record(self, catalog_id, registro_id):
        return {"registro_id": registro_id, "NUM_EMPLEADO": "7"}

    def create_record(self, catalog_id, data, user):
        self.created.append(data)

        return {"status": "ok", "registro_id": "r9"}

    def update_record(self, catalog_id, registro_id, data, user, current_record=None):
        self.updated.append(data)

        return {"status": "ok"}


class Names(unittest.TestCase):
    def setUp(self):
        self.names = fn.AliasNames(FIELDS)

    def test_el_alias_sale_del_identificador_y_no_revela_el_nombre(self):
        for real, alias in ALIAS.items():
            self.assertEqual(self.names.out(real), alias)
            self.assertEqual(self.names.inn(alias), real)
            self.assertNotIn(real.lower(), alias)

    def test_los_nombres_se_traducen_sin_importar_mayusculas(self):
        self.assertEqual(self.names.out("num_empleado"), "c_aaaa1111")
        self.assertEqual(self.names.inn("C_AAAA1111"), "NUM_EMPLEADO")

    def test_columnas_de_sistema_y_desconocidas_pasan_igual(self):
        self.assertEqual(self.names.out("registro_id"), "registro_id")
        self.assertEqual(self.names.inn("_vigencia_desde"), "_vigencia_desde")
        self.assertEqual(self.names.out("OTRA"), "OTRA")

    def test_registro_incluye_las_columnas_derivadas_de_referencias(self):
        record = self.names.record({"registro_id": "r1", "NUM_EMPLEADO": "7", "_ref_NUM_EMPLEADO_estado": "ok", "_ref_NUM_EMPLEADO_presentacion": "Ana"})

        self.assertEqual(record, {"registro_id": "r1", "c_aaaa1111": "7", "_ref_c_aaaa1111_estado": "ok", "_ref_c_aaaa1111_presentacion": "Ana"})

    def test_el_registro_no_entrega_columnas_de_campos_desactivados(self):
        record = self.names.record({"registro_id": "r1", "fecha_creacion": "2026-01-01", "_activo": True, "NUM_EMPLEADO": "7", "SUELDO_RETIRADO": "1000"})

        self.assertEqual(record, {"registro_id": "r1", "fecha_creacion": "2026-01-01", "_activo": True, "c_aaaa1111": "7"})

    def test_el_detalle_de_referencias_se_entrega_por_alias(self):
        original = {"NUM_EMPLEADO": "7", "_referencias": {"NUM_EMPLEADO": {"presentacion": "Ana", "estado": "OK"}}}
        record = self.names.record(original)

        self.assertEqual(record, {"c_aaaa1111": "7", "_referencias": {"c_aaaa1111": {"presentacion": "Ana", "estado": "OK"}}})
        self.assertIn("NUM_EMPLEADO", original["_referencias"])          # no modifica la fila original

    def test_filtros_y_definiciones_van_en_los_dos_sentidos(self):
        definition = {"search": "x", "filters": [{"field": "c_aaaa1111", "op": "eq", "value": "7"}], "estado": "activos"}
        real = self.names.definition_in(definition)

        self.assertEqual(real["filters"][0]["field"], "NUM_EMPLEADO")
        self.assertEqual(self.names.definition_out(real), definition)
        self.assertEqual(self.names.columns_in("c_aaaa1111, c_bbbb2222"), "NUM_EMPLEADO,ESTATUS")

    def test_un_filtro_guardado_sobre_un_campo_desactivado_no_se_entrega(self):
        stored = {"filters": [{"field": "NUM_EMPLEADO", "op": "eq", "value": "7"}, {"field": "SUELDO_RETIRADO", "op": "eq", "value": "1000"}, {"field": "fecha_creacion", "op": "eq", "value": "x"}]}
        result = self.names.filter_sets_out({"definition": stored})

        self.assertEqual([item["field"] for item in result["definition"]["filters"]], ["c_aaaa1111", "fecha_creacion"])
        self.assertNotIn("SUELDO_RETIRADO", json.dumps(result))
        self.assertEqual(len(stored["filters"]), 3)

    def test_el_esquema_lleva_alias_y_la_funcion_de_los_campos_convencionales(self):
        schema = self.names.schema_out([dict(field) for field in FIELDS])

        self.assertEqual([field["nombre_campo"] for field in schema], ["c_aaaa1111", "c_bbbb2222", "c_cccc3333"])
        self.assertEqual([field.get("funcion") for field in schema], [None, "estatus", "foto"])

    def test_un_mensaje_que_nombra_una_columna_usa_la_etiqueta(self):
        self.assertEqual(self.names.text("Campo obligatorio faltante: NUM_EMPLEADO"), "Campo obligatorio faltante: Número de empleado")
        self.assertEqual(self.names.text("El campo NUM_EMPLEADOS no existe"), "El campo NUM_EMPLEADOS no existe")        # solo palabras completas

        with self.assertRaises(HTTPException) as caught:
            with self.names.errors():
                raise HTTPException(status_code=400, detail="Falta NUM_EMPLEADO")

        self.assertEqual(caught.exception.detail, "Falta Número de empleado")

    def test_cabeceras_de_archivo_con_etiqueta_tambien_las_derivadas(self):
        self.assertEqual(self.names.header("NUM_EMPLEADO"), "Número de empleado")
        self.assertEqual(self.names.header("NUM_EMPLEADO (estado)"), "Número de empleado (estado)")
        self.assertEqual(self.names.header("_activo"), "_activo")

    def test_admin_y_super_admin_no_cambian_nada(self):
        for actor in (ADMIN_A, SUPER):
            names = fn.names_for(actor, "orgA", "c1", lambda _: self.fail("no debe leer campos"))

            self.assertIs(names, fn.REAL_NAMES)
            self.assertEqual(names.record({"NUM_EMPLEADO": 1}), {"NUM_EMPLEADO": 1})

    def test_los_roles_restringidos_son_viewer_y_editor(self):
        self.assertTrue(fn.is_restricted(VIEWER, "orgA"))
        self.assertTrue(fn.is_restricted(EDITOR, "orgA"))
        self.assertFalse(fn.is_restricted(ADMIN_A, "orgA"))
        self.assertFalse(fn.is_restricted(SUPER, "orgA"))


class Http(HttpCase):
    def setUp(self):
        super().setUp()
        self.service = Service()
        from app.routes import catalogs as catalogs_routes
        from app.utils import authorization as az

        for patcher in (mock.patch.object(catalogs_routes, "catalog_service", self.service), mock.patch.object(az, "catalog_service", self.service)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def send(self, method, path, actor, body=None):
        self.actor = actor
        headers = [("content-type", "application/json")] if body is not None else []
        status, _, raw = asyncio.run(arequest(method, path, headers=headers, body=json.dumps(body).encode() if body is not None else b""))

        return status, raw.decode("utf-8"), json.loads(raw or b"null")

    def test_ninguna_respuesta_de_viewer_ni_editor_trae_un_nombre_fisico(self):
        for actor in (VIEWER, EDITOR):
            for path in ("/catalogs/c1/schema", "/catalogs/c1/records", "/catalogs/c1/records/r1", "/catalogs/c1"):
                with self.subTest(actor=actor["usuario_id"], path=path):
                    status, text, _ = self.send("GET", path, actor)

                    self.assertEqual(status, 200)

                    for real in ALIAS:
                        self.assertNotIn(real, text)

    def test_el_esquema_conserva_etiquetas_tipos_y_descripcion_para_quien_consulta(self):
        _, _, payload = self.send("GET", "/catalogs/c1/schema", VIEWER)
        by_alias = {field["nombre_campo"]: field for field in payload["fields"]}

        self.assertEqual(by_alias["c_aaaa1111"]["etiqueta"], "Número de empleado")
        self.assertEqual(by_alias["c_cccc3333"]["descripcion"], "Foto de credencial")
        self.assertEqual(by_alias["c_bbbb2222"]["funcion"], "estatus")
        self.assertEqual(by_alias["c_cccc3333"]["tipo"], "IMAGEN")

    def test_el_admin_conserva_los_nombres_reales_y_la_descripcion(self):
        _, _, payload = self.send("GET", "/catalogs/c1/schema", ADMIN_A)

        self.assertEqual([field["nombre_campo"] for field in payload["fields"]], list(ALIAS))
        self.assertEqual(payload["fields"][2]["descripcion"], "Foto de credencial")

        _, _, records = self.send("GET", "/catalogs/c1/records", ADMIN_A)

        self.assertIn("NUM_EMPLEADO", records["data"][0])

    def reference_responses(self, actor):
        """Listado, detalle e historial de un catalogo con un campo REFERENCIA (NUM_EMPLEADO), tal como los entrega el servicio."""

        def record():
            return {"registro_id": "r1", "NUM_EMPLEADO": "7", "_referencias": {"NUM_EMPLEADO": {"presentacion": "Ana", "estado": "OK"}}}

        history = {"entidad_id": "ent1", "versiones": [{"version": 1, "vigente": True, "valores": {"NUM_EMPLEADO": "7"}}], "consistente": True, "completo": True}

        with (
            mock.patch.object(self.service, "list_records_page", lambda *a, **k: {"data": [record()], "total": 1}, create=True),
            mock.patch.object(self.service, "get_record", lambda *a, **k: record(), create=True),
            mock.patch("app.routes.catalogs.temporal_service.is_superseded", return_value=False),
            mock.patch("app.routes.catalogs.temporal_service.history", return_value=history),
        ):
            answers = [self.send("GET", path, actor) for path in ("/catalogs/c1/records", "/catalogs/c1/records/r1", "/catalogs/c1/entities/ent1/history")]

        self.assertEqual([status for status, _, _ in answers], [200, 200, 200])

        return [text for _, text, _ in answers], [answers[0][2]["data"][0], answers[1][2]], answers[2][2]["versiones"][0]["valores"]

    def test_referencias_en_listado_detalle_e_historial_van_por_alias_para_viewer_y_editor(self):
        for actor in (VIEWER, EDITOR):
            with self.subTest(actor=actor["usuario_id"]):
                texts, records, values = self.reference_responses(actor)

                for text in texts:
                    self.assertNotIn("NUM_EMPLEADO", text)

                for record in records:
                    self.assertEqual(record["c_aaaa1111"], "7")
                    self.assertEqual(record["_referencias"], {"c_aaaa1111": {"presentacion": "Ana", "estado": "OK"}})

                self.assertEqual(values, {"c_aaaa1111": "7"})

    def test_admin_y_super_admin_conservan_los_nombres_reales_en_las_referencias(self):
        for actor in (ADMIN_A, SUPER):
            with self.subTest(actor=actor["usuario_id"]):
                _, records, values = self.reference_responses(actor)

                for record in records:
                    self.assertEqual(record["_referencias"], {"NUM_EMPLEADO": {"presentacion": "Ana", "estado": "OK"}})

                self.assertEqual(values, {"NUM_EMPLEADO": "7"})

    def test_los_filtros_del_listado_llegan_al_servicio_con_el_nombre_real(self):
        filters = json.dumps([{"field": "c_aaaa1111", "op": "eq", "value": "7"}])
        status, _, payload = self.send("GET", f"/catalogs/c1/records?filters={filters}", EDITOR)

        self.assertEqual(status, 200)
        self.assertEqual(self.service.page_calls[-1]["filters"][0]["field"], "NUM_EMPLEADO")
        self.assertEqual(payload["data"][0]["c_aaaa1111"], "7")

    def test_alta_y_edicion_traducen_las_claves_al_nombre_real(self):
        with mock.patch("app.routes.catalogs.validate_image_name_value", lambda *a: None):
            status, _, _ = self.send("POST", "/catalogs/c1/records", EDITOR, {"c_aaaa1111": "9", "c_bbbb2222": True})
            self.assertEqual(status, 200)
            self.assertEqual(self.service.created[-1], {"NUM_EMPLEADO": "9", "ESTATUS": True})

            status, _, _ = self.send("PUT", "/catalogs/c1/records/r1", EDITOR, {"c_aaaa1111": "10"})
            self.assertEqual(status, 200)
            self.assertEqual(self.service.updated[-1], {"NUM_EMPLEADO": "10"})

    def test_un_error_de_validacion_nombra_la_etiqueta_no_la_columna(self):
        def reject(**kwargs):
            raise HTTPException(status_code=400, detail="Campo obligatorio faltante: NUM_EMPLEADO")

        self.service.create_record = lambda catalog_id, data, user: reject()

        with mock.patch("app.routes.catalogs.validate_image_name_value", lambda *a: None):
            status, text, payload = self.send("POST", "/catalogs/c1/records", EDITOR, {})

        self.assertEqual(status, 400)
        self.assertEqual(payload["detail"], "Campo obligatorio faltante: Número de empleado")
        self.assertNotIn("NUM_EMPLEADO", text)


class ImportNames(unittest.TestCase):
    """EDITOR y VIEWER solo conocen nombres VISIBLES: un archivo con el nombre fisico de la columna no se reconoce; ADMIN y SUPER_ADMIN siguen aceptando ambos."""

    HEADERS_LABELS = ["Número de empleado", "Estatus", "Foto"]
    HEADERS_REAL = ["NUM_EMPLEADO", "ESTATUS", "FOTO"]

    def match(self, headers, restricted):
        from app.services import import_config
        from app.services.catalog_import_service import match_columns

        with import_config.visible_names_only(restricted):
            return match_columns(FIELDS, headers, "")

    def suggest(self, headers, restricted):
        from app.services import import_config
        from app.services.catalog_import_service import normalize_header

        with import_config.visible_names_only(restricted):
            return import_config.suggest_mapping(FIELDS, headers, normalize_header)

    def test_con_etiquetas_todos_los_roles_importan(self):
        for restricted in (True, False):
            with self.subTest(restricted=restricted):
                self.assertEqual(self.match(self.HEADERS_LABELS, restricted), [0, 1, 2])

    def test_el_nombre_fisico_solo_lo_reconocen_admin_y_super_admin(self):
        self.assertEqual(self.match(self.HEADERS_REAL, False), [0, 1, 2])

        with self.assertRaises(HTTPException) as caught:
            self.match(self.HEADERS_REAL, True)

        self.assertEqual(caught.exception.status_code, 400)

    def test_la_sugerencia_de_mapeo_para_roles_restringidos_ignora_nombres_fisicos(self):
        self.assertIsNone(self.suggest(self.HEADERS_REAL, True)["NUM_EMPLEADO"])                  # ESTATUS y FOTO coinciden con su etiqueta; el nombre fisico distinto no
        self.assertEqual(self.suggest(self.HEADERS_LABELS, True), {"NUM_EMPLEADO": 0, "ESTATUS": 1, "FOTO": 2})
        self.assertEqual(self.suggest(self.HEADERS_REAL, False), {"NUM_EMPLEADO": 0, "ESTATUS": 1, "FOTO": 2})

    def test_el_modo_no_se_queda_activo_fuera_de_la_importacion(self):
        from app.services import import_config

        with import_config.visible_names_only(True):
            self.assertEqual(import_config.header_names(FIELDS[0]), ["Número de empleado"])

        self.assertEqual(import_config.header_names(FIELDS[0]), ["NUM_EMPLEADO", "Número de empleado"])

    def test_la_importacion_de_un_editor_activa_el_modo_y_la_de_un_admin_no(self):
        from app.services import import_config

        seen = []

        def spy(*args, **kwargs):
            seen.append(import_config.header_names(FIELDS[0]))

            return {"campos": [], "mapeo_sugerido": {}}

        for restricted in (True, False):
            with import_config.visible_names_only(restricted):
                spy()

        self.assertEqual(seen, [["Número de empleado"], ["NUM_EMPLEADO", "Número de empleado"]])


class Collisions(unittest.TestCase):
    def test_dos_identificadores_con_el_mismo_alias_nunca_mezclan_columnas(self):
        fields = [
            {"campo_id": "a-1", "nombre_campo": "UNO", "etiqueta": "Uno", "tipo": "STRING"},
            {"campo_id": "a1", "nombre_campo": "DOS", "etiqueta": "Dos", "tipo": "STRING"},
        ]
        names = fn.AliasNames(fields)
        first, second = names.out("UNO"), names.out("DOS")

        self.assertNotEqual(first.upper(), second.upper())
        self.assertEqual((names.inn(first), names.inn(second)), ("UNO", "DOS"))
        self.assertEqual(fn.AliasNames(fields).out("DOS"), second)                              # el alias es estable entre peticiones
        self.assertNotIn("dos", second.replace("c_", ""))                                       # sigue sin revelar el nombre

    def test_etiquetas_repetidas_no_exponen_nombres_fisicos_en_los_mensajes(self):
        fields = [
            {"campo_id": "x1", "nombre_campo": "MONTO_A", "etiqueta": "Monto", "tipo": "INT64"},
            {"campo_id": "x2", "nombre_campo": "MONTO_B", "etiqueta": "Monto", "tipo": "INT64"},
        ]
        names = fn.AliasNames(fields)
        text = names.text('El campo "MONTO_B" debe ser un número entero.')

        self.assertNotIn("MONTO_B", text)
        self.assertIn("Monto", text)
        self.assertNotEqual(names.out("MONTO_A"), names.out("MONTO_B"))


if __name__ == "__main__":
    unittest.main()
