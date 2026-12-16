"""Campos calculados, fase 2: metadata y CRUD de campos (bandera, creacion, edicion, baja, dependencias, visibilidad y auditoria). Sin red: BigQuery simulado.

La vista de BigQuery, las lecturas de registros, la importacion y la exportacion NO forman parte de esta fase; aqui solo se comprueba que la metadata se guarda
bien, que el CRUD respeta el contrato actual y que los campos normales siguen comportandose igual.

    python -m unittest discover -s tests -p "test_calculated_fields_crud.py" -v
"""

import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.routes import catalogs as routes
    from app.services import catalog_service as mod
    from app.services import visibility as vis
    from app.services.audit_service import AuditAction, Outcome, audit_service
    from app.services.catalog_service import UNSET, CalculatedFieldRejection, catalog_service
    from app.utils.cache import metadata_cache

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
CATALOG = {
    "catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
    "permite_imagenes": False, "campo_nombre_imagen": None,
}


def field(campo_id, nombre, tipo, orden, calculo=None, activo=True, obligatorio=False):
    return {
        "campo_id": campo_id, "catalogo_id": CAT, "nombre_campo": nombre, "etiqueta": nombre.title(), "tipo": tipo,
        "obligatorio": obligatorio, "orden": orden, "activo": activo, "calculo": calculo, "calculado": isinstance(calculo, dict),
    }


AGE_FORMULA = {"v": 1, "op": "AGE", "args": [{"field": "f-nac"}], "timezone": "America/Hermosillo"}
TOTAL_FORMULA = {"v": 1, "op": "MULTIPLY", "args": [{"field": "f-prec"}, {"field": "f-cant"}]}


def base_fields():
    return [
        field("f-nac", "FECHA_NACIMIENTO", "DATE", 1),
        field("f-nom", "NOMBRE", "STRING", 2),
        field("f-cant", "CANTIDAD", "INT64", 3),
        field("f-prec", "PRECIO", "NUMERIC", 4),
    ]


class FakeJob:
    def __init__(self, rows=None, affected=1):
        self.rows = rows or []
        self.num_dml_affected_rows = affected

    def result(self):
        return self.rows


class Row:
    def __init__(self, data):
        self.data = data

    def items(self):
        return self.data.items()


class FakeClient:
    def __init__(self, rows=None, calculo_column=False):
        self.rows = rows or []
        self.calls = []
        self.calculo_column = calculo_column

    def get_table(self, ref):
        names = ["campo_id", "catalogo_id", "nombre_campo", "etiqueta", "tipo", "obligatorio", "orden", "activo"] + (["calculo"] if self.calculo_column else [])

        return SimpleNamespace(schema=[SimpleNamespace(name=name, field_type="STRING") for name in names])

    def query(self, sql, job_config=None):
        params = {p.name: (p.type_, p.value) for p in (job_config.query_parameters if job_config else [])}
        self.calls.append((sql, params))

        return FakeJob(self.rows)

    @property
    def writes(self):
        return [(sql, params) for sql, params in self.calls if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "BEGIN"))]       # el alta es un script BEGIN ... INSERT ... COMMIT (fila de control)


class World(unittest.TestCase):
    """Servicio con catalogo, campos y cliente de BigQuery simulados; la bandera se enciende o apaga por prueba."""

    enabled = True

    def setUp(self):
        self.fields = base_fields()
        self.client = FakeClient()
        metadata_cache.clear()

        patchers = [
            mock.patch.object(mod.settings, "calculated_fields_enabled", self.enabled),
            mock.patch.object(mod.bigquery_service, "client", self.client),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in self.fields]),
            mock.patch.object(catalog_service, "_fetch_table", lambda ref: None),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def create(self, nombre="EDAD", etiqueta="Edad", tipo=None, obligatorio=False, orden=10, calculo=None, **kw):
        return catalog_service.create_catalog_field(CAT, nombre, etiqueta, tipo, obligatorio, orden, "u", calculo=calculo, **kw)

    def update(self, campo_id, etiqueta="Etiqueta", tipo=None, obligatorio=False, orden=10, calculo=UNSET):
        return catalog_service.update_catalog_field(CAT, campo_id, etiqueta, tipo, obligatorio, orden, calculo=calculo)

    def rejected(self, call, status, code=None):
        with self.assertRaises(CalculatedFieldRejection) as caught:
            call()

        self.assertEqual(caught.exception.status_code, status)

        if code is not None:
            self.assertEqual(caught.exception.code, code)

        return caught.exception


class FeatureFlag(unittest.TestCase):
    def test_por_defecto_esta_apagada(self):
        self.assertIs(mod.settings.__class__.model_fields["calculated_fields_enabled"].default, False)

    def test_la_bandera_no_vive_en_el_codigo_de_railway(self):
        # Solo configuracion local/DEV: nada de IaC ni de despliegue la menciona.
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        for relative in (os.path.join(".railway", "railway.ts"),):
            with open(os.path.join(root, relative), encoding="utf-8") as handle:
                self.assertNotIn("CALCULATED_FIELDS_ENABLED", handle.read())


class FlagOff(World):
    enabled = False

    def test_crear_un_campo_normal_no_menciona_calculo(self):
        result = self.create(nombre="EXTRA", etiqueta="Extra", tipo="STRING", orden=9)

        sql, params = self.client.writes[0]

        self.assertNotIn("calculo", sql)
        self.assertNotIn("calculo", params)
        self.assertEqual(set(result), {"status", "message", "campo_id"})

    def test_con_la_bandera_apagada_un_calculo_se_rechaza(self):
        self.rejected(lambda: self.create(calculo=AGE_FORMULA), 400, "calculated_disabled")
        self.assertEqual(self.client.writes, [])

    def test_con_la_bandera_apagada_no_se_puede_actualizar_con_calculo(self):
        self.rejected(lambda: self.update("f-nom", tipo="STRING", calculo=AGE_FORMULA), 400, "calculated_disabled")

    def test_borrar_un_campo_normal_es_igual_con_la_bandera_apagada(self):
        # Se leen los campos solo para detectar calculados ocultos (409); sin ellos no hay logica de dependencias y la respuesta es la de siempre.
        calls = []

        with mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: calls.append(cid) or []):
            result = catalog_service.deactivate_catalog_field(CAT, "f-nom")

        self.assertEqual(calls, [CAT])
        self.assertEqual(result, {"status": "ok", "message": "Campo eliminado correctamente", "campo_id": "f-nom"})

class FieldsReading(unittest.TestCase):
    """get_catalog_fields real (sin el parche de World) contra filas simuladas."""

    def read(self, rows, enabled, calculo_column=False):
        client = FakeClient([Row(r) for r in rows], calculo_column=calculo_column)
        metadata_cache.clear()

        with mock.patch.object(mod.settings, "calculated_fields_enabled", enabled), mock.patch.object(mod.bigquery_service, "client", client):
            fields = catalog_service.get_catalog_fields(CAT)

        return client.calls[0][0], fields

    def test_encendida_lee_calculo_como_texto_json(self):
        formula = json.dumps(AGE_FORMULA)
        sql, fields = self.read(
            [
                {"campo_id": "1", "nombre_campo": "NOMBRE", "tipo": "STRING", "orden": 1, "activo": True, "calculo": "null"},
                {"campo_id": "2", "nombre_campo": "EDAD", "tipo": "INT64", "orden": 2, "activo": True, "calculo": formula},
                {"campo_id": "3", "nombre_campo": "OTRO", "tipo": "STRING", "orden": 3, "activo": True, "calculo": None},
            ],
            True,
        )

        self.assertIn("TO_JSON_STRING(calculo) AS calculo", sql)
        self.assertEqual([f["calculado"] for f in fields], [False, True, False])
        self.assertIsNone(fields[0]["calculo"])
        self.assertEqual(fields[1]["calculo"], AGE_FORMULA)

    def test_la_descripcion_se_lee_de_la_fila_con_alias_en_ambas_consultas(self):
        """BigQuery rechaza TO_JSON_STRING(<tabla>) sin alias (DEV 11/12/2026: "Unrecognized name: catalogos_campos"): la fila debe llamarse `cf` en FROM."""

        for enabled in (False, True):
            sql, _ = self.read([{"campo_id": "1", "nombre_campo": "NOMBRE", "tipo": "STRING", "orden": 1, "activo": True, "descripcion": "Texto"}], enabled)
            self.assertIn("JSON_VALUE(TO_JSON_STRING(cf), '$.descripcion') AS descripcion", sql)
            self.assertRegex(sql, r"FROM `[^`]*\.catalogos_campos` cf\b")
            self.assertNotIn("TO_JSON_STRING(catalogos_campos)", sql)

    def test_apagada_la_consulta_y_las_filas_son_las_de_siempre(self):
        sql, fields = self.read([{"campo_id": "1", "nombre_campo": "NOMBRE", "tipo": "STRING", "orden": 1, "activo": True}], False)

        self.assertNotIn("calculo", sql)
        self.assertEqual(fields, [{"campo_id": "1", "nombre_campo": "NOMBRE", "tipo": "STRING", "orden": 1, "activo": True}])


class CreateCalculated(World):
    def test_age_valido_guarda_la_formula_normalizada_y_el_tipo_inferido(self):
        result = self.create(calculo={"v": 1, "op": "AGE", "args": [{"field": "f-nac"}]})

        sql, params = self.client.writes[0]

        self.assertIn("PARSE_JSON(@calculo)", sql)
        self.assertEqual(params["tipo"], ("STRING", "INT64"))
        self.assertEqual(json.loads(params["calculo"][1]), AGE_FORMULA)           # zona explicita por defecto
        self.assertEqual(params["calculo"][0], "STRING")                          # viaja como parametro, no concatenada
        self.assertNotIn("America/Hermosillo", sql)
        self.assertEqual(result["tipo"], "INT64")
        self.assertIs(result["calculado"], True)
        self.assertEqual(result["operacion"], "AGE")
        self.assertEqual(result["dependencias"], ["FECHA_NACIMIENTO"])

    def test_multiply_valido_infiere_numeric(self):
        result = self.create(nombre="TOTAL", etiqueta="Total", calculo=TOTAL_FORMULA)

        self.assertEqual(self.client.writes[0][1]["tipo"], ("STRING", "NUMERIC"))
        self.assertEqual(result["dependencias"], ["PRECIO", "CANTIDAD"])

    def test_enteros_con_enteros_infiere_int64(self):
        self.fields.append(field("f-uni", "UNIDADES", "INT64", 5))
        self.create(nombre="TOTAL", etiqueta="Total", calculo={"v": 1, "op": "MULTIPLY", "args": [{"field": "f-cant"}, {"field": "f-uni"}]})

        self.assertEqual(self.client.writes[0][1]["tipo"], ("STRING", "INT64"))

    def test_obligatorio_se_fuerza_a_false(self):
        self.create(obligatorio=True, calculo=AGE_FORMULA)

        self.assertEqual(self.client.writes[0][1]["obligatorio"], ("BOOL", False))

    def test_el_tipo_opcional_debe_coincidir_con_el_inferido(self):
        self.create(tipo="int64", calculo=AGE_FORMULA)                               # coincide (sin distinguir mayusculas)
        self.assertEqual(len(self.client.writes), 1)

        error = self.rejected(lambda: self.create(nombre="EDAD2", orden=11, tipo="STRING", calculo=AGE_FORMULA), 400, "type_mismatch")
        self.assertIn("INT64", error.detail)
        self.assertEqual(len(self.client.writes), 1)                                  # el contradictorio no escribio nada

    def test_dependencia_inexistente(self):
        self.rejected(lambda: self.create(calculo={"v": 1, "op": "AGE", "args": [{"field": "f-no-existe"}]}), 400, "field_not_found")
        self.assertEqual(self.client.writes, [])

    def test_dependencia_inactiva(self):
        self.fields.append(field("f-off", "VIEJA", "DATE", 6, activo=False))

        self.rejected(lambda: self.create(calculo={"v": 1, "op": "AGE", "args": [{"field": "f-off"}]}), 400, "field_inactive")

    def test_dependencia_calculada_esta_prohibida(self):
        self.fields.append(field("f-edad", "EDAD", "INT64", 6, calculo=AGE_FORMULA))

        self.rejected(
            lambda: self.create(nombre="EDAD2", orden=11, calculo={"v": 1, "op": "ADD", "args": [{"field": "f-edad"}, {"number": "1"}]}),
            400, "field_calculated",
        )
        self.assertEqual(self.client.writes, [])

    def test_dependencia_de_tipo_incompatible(self):
        self.rejected(lambda: self.create(calculo={"v": 1, "op": "AGE", "args": [{"field": "f-nom"}]}), 400, "field_type")

    def test_formula_invalida_o_con_sql(self):
        self.rejected(lambda: self.create(calculo={"v": 1, "op": "AGE; DROP TABLE x", "args": [{"field": "f-nac"}]}), 400, "unknown_operation")
        self.rejected(lambda: self.create(calculo="AGE(FECHA)"), 400, "invalid_formula")
        self.rejected(lambda: self.create(calculo={}), 400)

    def test_nombre_duplicado_y_orden_duplicado_siguen_siendo_409_normales(self):
        with self.assertRaises(HTTPException) as caught:
            self.create(nombre="nombre", calculo=AGE_FORMULA)

        self.assertEqual(caught.exception.status_code, 409)

        with self.assertRaises(HTTPException) as caught:
            self.create(orden=3, calculo=AGE_FORMULA)

        self.assertEqual(caught.exception.status_code, 409)

    def test_el_nombre_cumple_la_politica_de_campos_nuevos(self):
        with self.assertRaises(HTTPException) as caught:
            self.create(nombre="ED AD", calculo=AGE_FORMULA)

        self.assertEqual(caught.exception.status_code, 400)

    def test_maximo_de_campos_calculados_por_catalogo(self):
        for index in range(mod.MAX_CALCULATED_FIELDS):
            self.fields.append(field(f"f-c{index}", f"CALC{index}", "INT64", 100 + index, calculo=AGE_FORMULA))

        self.rejected(lambda: self.create(orden=999, calculo=AGE_FORMULA), 400, "too_many_calculated_fields")

    def test_no_puede_llamarse_como_una_columna_fisica_existente(self):
        table = SimpleNamespace(schema=[SimpleNamespace(name="EDAD", field_type="INTEGER")])

        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: table), mock.patch.object(catalog_service, "_is_managed", lambda t, c: True):
            self.rejected(lambda: self.create(calculo=AGE_FORMULA), 409, "physical_column_clash")

        self.assertEqual(self.client.writes, [])

    def test_sin_comprobacion_fisica_en_catalogos_nuevos(self):
        with mock.patch.object(catalog_service, "_assert_no_physical_column", side_effect=AssertionError("no debe consultar BigQuery")):
            self.create(calculo=AGE_FORMULA, check_physical=False)

        self.assertEqual(len(self.client.writes), 1)


class CreateNormalUnchanged(World):
    """Con la bandera encendida, un campo normal se crea exactamente igual que con la apagada."""

    def test_el_insert_de_un_normal_es_identico_con_la_bandera_apagada_o_encendida(self):
        self.create(nombre="EXTRA", etiqueta="Extra", tipo="string", orden=9)
        on_sql, on_params = self.client.writes[-1]

        with mock.patch.object(mod.settings, "calculated_fields_enabled", False):
            self.create(nombre="EXTRA2", etiqueta="Extra", tipo="string", orden=11)

        off_sql, off_params = self.client.writes[-1]

        self.assertEqual(on_sql, off_sql)
        self.assertEqual(set(on_params), set(off_params))
        self.assertNotIn("calculo", on_sql)
        self.assertEqual(on_params["tipo"], ("STRING", "STRING"))

    def test_calculo_null_es_un_campo_normal(self):
        result = self.create(nombre="EXTRA", etiqueta="Extra", tipo="STRING", orden=9, calculo=None)

        self.assertEqual(set(result), {"status", "message", "campo_id"})

    def test_el_tipo_sigue_siendo_obligatorio_y_validado_en_un_normal(self):
        with self.assertRaises(HTTPException) as caught:
            self.create(nombre="EXTRA", tipo="GEOGRAPHY", orden=9)

        self.assertEqual(caught.exception.status_code, 400)

        with self.assertRaises(HTTPException) as caught:
            self.create(nombre="EXTRA", tipo=None, orden=9)

        self.assertEqual(caught.exception.status_code, 400)

    def test_obligatorio_de_un_normal_se_respeta(self):
        self.create(nombre="EXTRA", etiqueta="Extra", tipo="STRING", obligatorio=True, orden=9)

        self.assertEqual(self.client.writes[0][1]["obligatorio"], ("BOOL", True))


class UpdateFields(World):
    def setUp(self):
        super().setUp()
        self.fields.append(field("f-edad", "EDAD", "INT64", 6, calculo=AGE_FORMULA))

    def test_actualizar_etiqueta_y_orden_de_un_calculado_no_toca_la_formula(self):
        result = self.update("f-edad", etiqueta="Edad actual", orden=7, tipo=None)

        sql, params = self.client.writes[0]

        self.assertNotIn("PARSE_JSON", sql)
        self.assertIn("obligatorio = FALSE", sql)
        self.assertEqual(params["etiqueta"], ("STRING", "Edad actual"))
        self.assertEqual(params["orden"], ("INT64", 7))
        self.assertEqual(params["tipo"], ("STRING", "INT64"))
        self.assertEqual(result["tipo"], "INT64")
        self.assertIs(result["calculado"], True)

    def test_cambiar_la_formula_actualiza_calculo_y_tipo(self):
        result = self.update("f-edad", calculo={"v": 1, "op": "DATE_DIFF", "args": [{"field": "f-nac"}]})

        sql, params = self.client.writes[0]

        self.assertIn("calculo = PARSE_JSON(@calculo)", sql)
        self.assertEqual(json.loads(params["calculo"][1])["op"], "DATE_DIFF")
        self.assertEqual(result["operacion"], "DATE_DIFF")

    def test_el_tipo_de_un_calculado_sigue_derivado_de_la_formula(self):
        self.update("f-edad", tipo="INT64")                                          # el que ya tiene: aceptado

        self.rejected(lambda: self.update("f-edad", tipo="STRING"), 400, "type_mismatch")
        self.rejected(
            lambda: self.update("f-edad", tipo="INT64", calculo={"v": 1, "op": "MULTIPLY", "args": [{"field": "f-prec"}, {"field": "f-cant"}]}),
            400, "type_mismatch",
        )

    def test_obligatorio_se_fuerza_a_false(self):
        self.update("f-edad", obligatorio=True)

        self.assertIn("obligatorio = FALSE", self.client.writes[0][0])
        self.assertNotIn("obligatorio", self.client.writes[0][1])

    def test_no_se_puede_convertir_un_normal_en_calculado(self):
        self.rejected(lambda: self.update("f-nom", tipo="STRING", calculo=AGE_FORMULA), 409, "calculated_conversion")
        self.assertEqual(self.client.writes, [])

    def test_no_se_puede_convertir_un_calculado_en_normal(self):
        self.rejected(lambda: self.update("f-edad", tipo="INT64", calculo=None), 409, "calculated_conversion")
        self.assertEqual(self.client.writes, [])

    def test_un_normal_con_calculo_null_no_cambia_nada(self):
        self.update("f-nom", tipo="STRING", calculo=None)

        self.assertNotIn("calculo", self.client.writes[0][0])

    def test_actualizar_un_normal_es_igual_con_o_sin_la_clave_calculo(self):
        self.update("f-nom", tipo="STRING")
        without = self.client.writes[-1]

        self.update("f-nom", tipo="STRING", calculo=None)

        self.assertEqual(self.client.writes[-1][0], without[0])

    def test_orden_duplicado_en_un_calculado(self):
        with self.assertRaises(HTTPException) as caught:
            self.update("f-edad", orden=3)

        self.assertEqual(caught.exception.status_code, 409)

    def test_la_formula_nueva_no_puede_depender_de_otro_calculado(self):
        self.fields.append(field("f-otro", "OTRO", "INT64", 8, calculo=AGE_FORMULA))

        self.rejected(lambda: self.update("f-edad", calculo={"v": 1, "op": "ADD", "args": [{"field": "f-otro"}, {"number": "1"}]}), 400, "field_calculated")

    def test_una_formula_no_puede_depender_de_si_misma(self):
        self.rejected(lambda: self.update("f-edad", calculo={"v": 1, "op": "ADD", "args": [{"field": "f-edad"}, {"number": "1"}]}), 400, "field_calculated")

    def test_campo_inexistente_sigue_dando_404(self):
        client = self.client
        client.query = lambda sql, job_config=None: FakeJob(affected=0)

        with self.assertRaises(HTTPException) as caught:
            self.update("f-fantasma", tipo="STRING")

        self.assertEqual(caught.exception.status_code, 404)


class DependenciesAndTypeChanges(World):
    def setUp(self):
        super().setUp()
        self.fields.append(field("f-total", "TOTAL", "NUMERIC", 6, calculo=TOTAL_FORMULA))
        self.fields.append(field("f-edad", "EDAD", "INT64", 7, calculo=AGE_FORMULA))

    def test_eliminar_una_dependencia_es_409_y_nombra_los_campos_afectados(self):
        error = self.rejected(lambda: catalog_service.deactivate_catalog_field(CAT, "f-prec"), 409, "field_has_dependents")

        self.assertIn("PRECIO", error.detail)
        self.assertIn("TOTAL", error.detail)
        self.assertEqual(self.client.writes, [])

    def test_varios_calculados_se_listan_todos(self):
        self.fields.append(field("f-total2", "TOTAL2", "NUMERIC", 8, calculo=TOTAL_FORMULA))

        error = self.rejected(lambda: catalog_service.deactivate_catalog_field(CAT, "f-cant"), 409)

        self.assertIn("TOTAL", error.detail)
        self.assertIn("TOTAL2", error.detail)

    def test_eliminar_un_campo_sin_dependientes_funciona_igual(self):
        result = catalog_service.deactivate_catalog_field(CAT, "f-nom")

        # La respuesta de siempre; en un catalogo con calculados suma el estado de la vista (sin tabla fisica aqui: pendiente, sin error).
        self.assertEqual(
            result,
            {"status": "ok", "message": "Campo eliminado correctamente", "campo_id": "f-nom", "vista": {"action": "pending", "reason": "table_missing"}},
        )
        self.assertEqual(len(self.client.writes), 1)

    def test_eliminar_el_calculado_libera_a_la_dependencia(self):
        result = catalog_service.deactivate_catalog_field(CAT, "f-total")

        self.assertIs(result["calculado"], True)
        self.assertEqual(result["operacion"], "MULTIPLY")
        self.assertEqual(result["dependencias"], ["PRECIO", "CANTIDAD"])

        self.fields = [f for f in self.fields if f["campo_id"] != "f-total"]
        catalog_service.deactivate_catalog_field(CAT, "f-prec")                        # ya no hay dependientes

    def test_un_calculado_inactivo_no_bloquea(self):
        self.fields = [dict(f, activo=False) if f["campo_id"] == "f-total" else f for f in self.fields]

        catalog_service.deactivate_catalog_field(CAT, "f-prec")

        self.assertEqual(len(self.client.writes), 1)

    def test_cambiar_el_tipo_de_una_dependencia_a_uno_incompatible_es_409(self):
        error = self.rejected(lambda: self.update("f-cant", tipo="STRING", orden=3), 409, "dependency_type_change")

        self.assertIn("CANTIDAD", error.detail)
        self.assertIn("TOTAL", error.detail)
        self.assertEqual(self.client.writes, [])

    def test_un_cambio_de_tipo_que_altera_el_tipo_de_salida_tambien_es_409(self):
        self.fields.append(field("f-uni", "UNIDADES", "INT64", 20))
        self.fields.append(field("f-suma", "SUMA", "INT64", 21, calculo={"v": 1, "op": "ADD", "args": [{"field": "f-cant"}, {"field": "f-uni"}]}))

        # INT64 -> NUMERIC dejaria la formula valida pero SUMA pasaria de INT64 a NUMERIC: no se cambia en silencio
        self.rejected(lambda: self.update("f-uni", tipo="NUMERIC", orden=20), 409, "dependency_type_change")

    def test_un_cambio_de_tipo_compatible_con_la_formula_se_permite(self):
        # CANTIDAD INT64 -> NUMERIC: TOTAL = PRECIO(NUMERIC) * CANTIDAD ya es NUMERIC, no cambia nada
        self.update("f-cant", tipo="NUMERIC", orden=3)

        self.assertEqual(self.client.writes[0][1]["tipo"], ("STRING", "NUMERIC"))

    def test_cambiar_el_tipo_de_un_campo_sin_dependientes_no_se_ve_afectado(self):
        self.update("f-nom", tipo="STRING", orden=2)
        self.assertEqual(len(self.client.writes), 1)

        self.update("f-nom", tipo="INT64", orden=2)                                    # sin tabla fisica el tipo es editable
        self.assertEqual(self.client.writes[-1][1]["tipo"], ("STRING", "INT64"))

    def test_no_hay_encadenamiento_calculado_a_calculado(self):
        self.rejected(
            lambda: self.create(nombre="COMBO", orden=30, calculo={"v": 1, "op": "ADD", "args": [{"field": "f-total"}, {"number": "1"}]}),
            400, "field_calculated",
        )


class RecordGuards(World):
    """Minimo necesario de fase 2: un campo calculado no tiene columna fisica ni acepta captura manual."""

    def setUp(self):
        super().setUp()
        self.fields.append(field("f-edad", "EDAD", "INT64", 6, calculo=AGE_FORMULA))

    def test_crear_registro_con_un_valor_para_el_calculado_es_400(self):
        with self.assertRaises(HTTPException) as caught:
            catalog_service.create_record(CAT, {"NOMBRE": "Ana", "EDAD": 30}, user="u")

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.client.writes, [])

    def test_actualizar_registro_con_un_valor_para_el_calculado_es_400(self):
        with self.assertRaises(HTTPException) as caught:
            catalog_service.update_record(CAT, "r1", {"EDAD": 31}, user="u")

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.client.writes, [])

    def test_la_tabla_fisica_no_crea_columna_para_el_calculado(self):
        executed = []

        with mock.patch.object(mod.bigquery_service, "execute_query", lambda sql: executed.append(sql)):
            result = catalog_service._create_or_update_table(CAT)

        self.assertNotIn("EDAD", result["added_columns"])
        self.assertNotIn("`EDAD`", executed[0])
        self.assertIn("`CANTIDAD`", executed[0])

    def test_el_estado_de_la_tabla_ignora_al_calculado(self):
        table = SimpleNamespace(
            schema=[SimpleNamespace(name=n, field_type=t) for n, t in (
                ("registro_id", "STRING"), ("FECHA_NACIMIENTO", "DATE"), ("NOMBRE", "STRING"), ("CANTIDAD", "INTEGER"), ("PRECIO", "NUMERIC"),
                ("fecha_creacion", "TIMESTAMP"), ("fecha_actualizacion", "TIMESTAMP"), ("creado_por", "STRING"), ("actualizado_por", "STRING"),
            )],
            labels={"managed_by": "catalog-manager", "catalogo_id": CAT},
        )

        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: table if ref == "p.d.t" else None), \
                mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(CATALOG)), \
                mock.patch.object(catalog_service, "get_catalog_row_any_status", lambda cid: dict(CATALOG)), \
                mock.patch.object(catalog_service, "_is_managed", lambda t, c: True):
            status = catalog_service.table_sync_status(CAT)

        self.assertEqual(status["missing_columns"], [])           # la parte fisica esta completa; la vista (aun inexistente) se prueba en la fase 3
        self.assertEqual(status["type_mismatches"], [])
        self.assertNotIn("EDAD", status["physical_fields"])


class Visibility(unittest.TestCase):
    ROWS = [
        {"campo_id": "1", "catalogo_id": CAT, "nombre_campo": "EDAD", "etiqueta": "Edad", "tipo": "INT64", "orden": 1, "activo": True, "obligatorio": False,
         "calculado": True, "calculo": AGE_FORMULA},
        {"campo_id": "2", "catalogo_id": CAT, "nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING", "orden": 2, "activo": True, "obligatorio": True,
         "calculado": False, "calculo": None},
    ]

    @staticmethod
    def person(role):
        return {"usuario_id": "u", "email": "x@example.invalid", "is_super_admin": role == "SUPER", "roles": [] if role == "SUPER" else [{"organizacion_id": "orgA", "rol": role}]}

    def serialize(self, role, rows=None):
        return vis.serialize_fields(self.person(role), "orgA", rows if rows is not None else self.ROWS)

    def test_viewer_conoce_si_es_calculado_pero_no_la_formula(self):
        for role in ("VIEWER", "EDITOR"):
            edad, nombre = self.serialize(role)

            self.assertIs(edad["calculado"], True)
            self.assertIs(nombre["calculado"], False)
            self.assertNotIn("calculo", edad)
            self.assertNotIn("calculo", nombre)

    def test_viewer_no_recibe_obligatorio_y_editor_si(self):
        self.assertNotIn("obligatorio", self.serialize("VIEWER")[0])
        self.assertIn("obligatorio", self.serialize("EDITOR")[0])

    def test_admin_y_super_admin_reciben_la_formula(self):
        for role in ("ADMIN", "SUPER"):
            edad, nombre = self.serialize(role)

            self.assertEqual(edad["calculo"], AGE_FORMULA)
            self.assertIsNone(nombre["calculo"])
            self.assertIs(edad["calculado"], True)

    def test_sin_rol_no_se_devuelve_nada(self):
        self.assertEqual(vis.serialize_fields({"usuario_id": "u", "roles": []}, "orgA", self.ROWS), [])

    def test_un_esquema_sin_la_metadata_se_serializa_igual_que_antes(self):
        legacy = [{k: v for k, v in row.items() if k not in ("calculado", "calculo")} for row in self.ROWS]

        for role in ("VIEWER", "EDITOR", "ADMIN", "SUPER"):
            for item in self.serialize(role, legacy):
                self.assertNotIn("calculado", item)
                self.assertNotIn("calculo", item)

    def test_las_listas_blancas(self):
        self.assertIn("calculado", vis.FIELD_VIEWER)
        self.assertNotIn("calculo", vis.FIELD_EDITOR)
        self.assertIn("calculo", vis.FIELD_FULL)


class Routes(unittest.TestCase):
    USER = {"usuario_id": "u-admin", "email": "a@example.invalid", "is_super_admin": False, "roles": []}

    def setUp(self):
        self.events = []
        patchers = [
            mock.patch.object(routes, "authorize_catalog", lambda *a, **k: SimpleNamespace(organization_id="orgA", catalog=dict(CATALOG))),
            mock.patch.object(routes.audit_service, "event", lambda actor, action, **details: self.events.append((action, details)) or True),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def last(self):
        return self.events[-1]

    def test_crear_un_calculado_audita_solo_metadata_segura(self):
        summary = {"status": "ok", "campo_id": "c1", "calculado": True, "tipo": "INT64", "operacion": "AGE", "dependencias": ["FECHA_NACIMIENTO"]}

        with mock.patch.object(routes.catalog_service, "create_catalog_field", lambda **kw: dict(summary)):
            routes.create_catalog_field(CAT, {"nombre_campo": "EDAD", "etiqueta": "Edad", "orden": 9, "calculo": AGE_FORMULA}, self.USER)

        action, details = self.last()

        self.assertEqual(action, AuditAction.CREATE_FIELD)
        self.assertEqual(details["metadata"], {"calculated": True, "operation": "AGE", "dependencies": ["FECHA_NACIMIENTO"]})
        self.assertEqual(details["field"], "EDAD")

        row = audit_service.build_row(self.USER, action, **details)
        stored = json.loads(row["metadata"])

        self.assertEqual(stored, {"calculated": True, "dependencies": ["FECHA_NACIMIENTO"], "operation": "AGE"})
        self.assertNotIn("v\":1", row["metadata"])                                    # la formula completa no se guarda

    def test_crear_un_normal_no_cambia_el_evento(self):
        with mock.patch.object(routes.catalog_service, "create_catalog_field", lambda **kw: {"status": "ok", "campo_id": "c2"}):
            routes.create_catalog_field(CAT, {"nombre_campo": "X", "etiqueta": "X", "tipo": "STRING", "orden": 9}, self.USER)

        action, details = self.last()

        self.assertIsNone(details["metadata"])
        self.assertEqual(set(details), {"organization_id", "catalog_id", "field", "metadata"})

    def test_el_route_pasa_calculo_y_deja_tipo_opcional(self):
        seen = {}

        with mock.patch.object(routes.catalog_service, "create_catalog_field", lambda **kw: seen.update(kw) or {"status": "ok"}):
            routes.create_catalog_field(CAT, {"nombre_campo": "EDAD", "etiqueta": "Edad", "orden": 9, "calculo": AGE_FORMULA}, self.USER)

        self.assertEqual(seen["calculo"], AGE_FORMULA)
        self.assertIsNone(seen["tipo"])

    def test_actualizar_distingue_calculo_ausente_de_null(self):
        seen = []

        with mock.patch.object(routes.catalog_service, "update_catalog_field", lambda **kw: seen.append(kw) or {"status": "ok"}):
            routes.update_catalog_field(CAT, "c1", {"etiqueta": "E", "orden": 1, "tipo": "STRING"}, self.USER)
            routes.update_catalog_field(CAT, "c1", {"etiqueta": "E", "orden": 1, "tipo": "STRING", "calculo": None}, self.USER)

        self.assertIs(seen[0]["calculo"], UNSET)
        self.assertIsNone(seen[1]["calculo"])

    def test_el_rechazo_por_dependencia_se_audita_como_rejected_y_se_vuelve_a_lanzar(self):
        def refuse(**kw):
            raise CalculatedFieldRejection(409, "lo usan los campos calculados TOTAL", "field_has_dependents")

        with mock.patch.object(routes.catalog_service, "deactivate_catalog_field", refuse):
            with self.assertRaises(CalculatedFieldRejection):
                routes.delete_catalog_field(CAT, "f-prec", self.USER)

        action, details = self.last()

        self.assertEqual(action, AuditAction.DELETE_FIELD)
        self.assertEqual(details["outcome"], Outcome.REJECTED)
        self.assertEqual(details["status_code"], 409)
        self.assertEqual(details["metadata"], {"calculated": True, "reason": "field_has_dependents"})
        self.assertNotIn("TOTAL", json.dumps(details, default=str))                    # ni el mensaje ni datos

    def test_un_rechazo_de_formula_al_crear_se_audita(self):
        def refuse(**kw):
            raise CalculatedFieldRejection(400, "formula no valida", "unknown_operation")

        with mock.patch.object(routes.catalog_service, "create_catalog_field", refuse):
            with self.assertRaises(CalculatedFieldRejection):
                routes.create_catalog_field(CAT, {"nombre_campo": "EDAD", "etiqueta": "Edad", "orden": 9, "calculo": {"v": 1}}, self.USER)

        action, details = self.last()

        self.assertEqual(action, AuditAction.CREATE_FIELD)
        self.assertEqual(details["outcome"], Outcome.REJECTED)
        self.assertEqual(details["metadata"]["reason"], "unknown_operation")

    def test_un_error_normal_no_calculado_no_genera_evento_nuevo(self):
        def conflict(**kw):
            raise HTTPException(status_code=409, detail="Ya existe un campo")

        with mock.patch.object(routes.catalog_service, "create_catalog_field", conflict):
            with self.assertRaises(HTTPException):
                routes.create_catalog_field(CAT, {"nombre_campo": "X", "etiqueta": "X", "tipo": "STRING", "orden": 9}, self.USER)

        self.assertEqual(self.events, [])

    def test_eliminar_un_calculado_audita_la_operacion(self):
        result = {"status": "ok", "campo_id": "c1", "calculado": True, "operacion": "MULTIPLY", "dependencias": ["PRECIO", "CANTIDAD"]}

        with mock.patch.object(routes.catalog_service, "deactivate_catalog_field", lambda **kw: dict(result)):
            routes.delete_catalog_field(CAT, "c1", self.USER)

        self.assertEqual(self.last()[1]["metadata"], {"calculated": True, "operation": "MULTIPLY", "dependencies": ["PRECIO", "CANTIDAD"]})

    def test_los_campos_siguen_exigiendo_manage_fields(self):
        with open(routes.__file__, encoding="utf-8") as handle:
            source = handle.read()

        for name in ("create_catalog_field", "update_catalog_field", "delete_catalog_field"):
            start = source.index(f"def {name}(")
            block = source[start:start + 600]

            self.assertIn("Permission.MANAGE_FIELDS", block)


if __name__ == "__main__":
    unittest.main()
