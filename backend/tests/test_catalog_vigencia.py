"""Historico por vigencia (H-B), piezas PURAS: modo y configuracion (`catalog_vigencia`), vista `__actual` (`actual_view`) y SQL de las operaciones (`temporal_sql`). Sin BigQuery, FastAPI ni red.

    python -m unittest discover -s tests -p "test_catalog_vigencia.py" -v
"""

import re
import unittest

from fastapi import HTTPException

from app.services import actual_view as av
from app.services import calculated_view as cv
from app.services import catalog_vigencia as vig
from app.services import temporal_sql as sql
from app.services import temporal_versions as tv


def field(name, tipo="STRING", key=False, versioned=False, **extra):
    return {"campo_id": name.lower(), "nombre_campo": name, "tipo": tipo, "activo": True, "orden": extra.pop("orden", 1), "clave_negocio": key, "versionado": versioned, **extra}


class Modes(unittest.TestCase):
    def test_validate_mode(self):
        self.assertEqual(vig.validate_mode(None), "actual")
        self.assertEqual(vig.validate_mode(" Historico "), "historico")
        self.assertEqual(vig.validate_mode("actual"), "actual")

        for bad in ("", "x", 5, ["historico"], "historic"):
            with self.subTest(bad=bad), self.assertRaises(vig.TemporalRejection) as caught:
                vig.validate_mode(bad)

            self.assertEqual(caught.exception.code, vig.TEMPORAL_MODE_INVALID)

    def test_modo_efectivo_de_metadata_anterior(self):
        for row in (None, {}, {"modo_vigencia": None}, {"modo_vigencia": ""}, {"modo_vigencia": "raro"}):
            self.assertEqual(vig.effective_mode(row), "actual", row)
            self.assertFalse(vig.is_historic(row))

        self.assertTrue(vig.is_historic({"modo_vigencia": "historico"}))

    def test_ortogonal_al_tipo(self):
        self.assertEqual(vig.validate_creation("historico", "normal", False), "historico")
        self.assertEqual(vig.validate_creation("actual", "objetivos", False), "actual")
        self.assertEqual(vig.validate_creation(None, "objetivos", False), "actual")
        self.assertEqual(vig.validate_creation("actual", "normal", True), "actual")

    def test_v1_rechaza_explicitamente_objetivos_e_imagenes_con_historico(self):
        with self.assertRaises(vig.TemporalRejection) as objetivos:
            vig.validate_creation("historico", "objetivos", False)

        self.assertEqual((objetivos.exception.code, objetivos.exception.status_code), (vig.TEMPORAL_OBJECTIVES_NOT_SUPPORTED, 400))

        with self.assertRaises(vig.TemporalRejection) as imagenes:
            vig.validate_creation("historico", "normal", True)

        self.assertEqual(imagenes.exception.code, vig.TEMPORAL_IMAGES_NOT_SUPPORTED)

    def test_el_tipo_no_se_valida_aqui(self):
        # un tipo desconocido lo decide catalog_type; este modulo no lo reinterpreta
        self.assertEqual(vig.validate_creation("historico", "raro", False), "historico")


class Rejection(unittest.TestCase):
    def test_forma_estable_y_estados(self):
        error = vig.TemporalRejection(vig.TEMPORAL_VERSION_CONFLICT)
        self.assertIsInstance(error, HTTPException)
        self.assertEqual(set(error.detail), {"code", "message"})
        self.assertEqual(error.status_code, 409)

        expected = {
            vig.TEMPORAL_MODE_INVALID: 400, vig.TEMPORAL_INVALID_EFFECTIVE_DATE: 400, vig.TEMPORAL_KEY_CHANGE_NOT_ALLOWED: 400, vig.TEMPORAL_INPUT_INVALID: 400,
            vig.TEMPORAL_CONFIGURATION_INVALID: 400, vig.TEMPORAL_ENTITY_NOT_FOUND: 404, vig.TEMPORAL_CONFIGURATION_IMMUTABLE: 409, vig.TEMPORAL_VERSION_REQUIRED: 409,
            vig.TEMPORAL_VERSION_CONFLICT: 409, vig.TEMPORAL_SERIALIZATION_CONFLICT: 409, vig.TEMPORAL_DELETE_NOT_ALLOWED: 409, vig.TEMPORAL_ENTITY_EXISTS: 409,
            vig.TEMPORAL_ALREADY_CLOSED: 409, vig.TEMPORAL_ALREADY_OPEN: 409, vig.TEMPORAL_INVARIANT_VIOLATION: 409, vig.TEMPORAL_NOT_HISTORIC: 409,
        }

        for code, status in expected.items():
            self.assertEqual(vig.TemporalRejection(code).status_code, status, code)

    def test_todos_los_codigos_tienen_mensaje_y_el_de_serializacion_es_distinto_al_de_version(self):
        codes = [v for k, v in vars(vig).items() if k.startswith("TEMPORAL_") and isinstance(v, str)]

        for code in codes:
            self.assertTrue(vig.MESSAGES[code], code)

        self.assertNotEqual(vig.TEMPORAL_SERIALIZATION_CONFLICT, vig.TEMPORAL_VERSION_CONFLICT)
        self.assertNotEqual(vig.MESSAGES[vig.TEMPORAL_SERIALIZATION_CONFLICT], vig.MESSAGES[vig.TEMPORAL_VERSION_CONFLICT])

    def test_motivo_opcional(self):
        self.assertEqual(vig.TemporalRejection(vig.TEMPORAL_INVARIANT_VIOLATION, reason="OVERLAP").detail["reason"], "OVERLAP")
        self.assertNotIn("reason", vig.TemporalRejection(vig.TEMPORAL_INVARIANT_VIOLATION).detail)

    def test_los_mensajes_no_filtran_infraestructura(self):
        for message in vig.MESSAGES.values():
            for leak in ("base-maestra", "raw_", "catalog_manager", "bigquery", "_entidad_id", "_vigencia"):
                self.assertNotIn(leak, message.lower())


class Configuration(unittest.TestCase):
    OK = [field("ID", key=True), field("NOMBRE"), field("AGENCIA", versioned=True), field("GRUPO", versioned=True)]

    def problem(self, fields):
        return vig.configuration_problem(fields)

    def test_valida(self):
        self.assertIsNone(self.problem(self.OK))
        vig.validate_configuration(self.OK)

    def test_clave_compuesta(self):
        fields = [field("A", key=True), field("B", key=True), field("C", versioned=True)]
        self.assertIsNone(self.problem(fields))
        self.assertEqual(vig.key_field_names(fields), ["A", "B"])
        self.assertEqual(vig.versioned_field_names(fields), ["C"])

    def test_sin_clave(self):
        self.assertIn("clave", self.problem([field("A"), field("B", versioned=True)]))

    def test_calculados_imagen_y_tecnicos_no_pueden_configurarse(self):
        self.assertIn("calculado", self.problem([field("A", key=True), field("B", versioned=True, calculado=True)]))
        self.assertIn("calculado", self.problem([field("A", key=True, calculo={"op": "X"})]))
        self.assertIn("imagen", self.problem([field("A", key=True), field("FOTO", "IMAGEN", versioned=True)]))
        self.assertIn("imagen", self.problem([field("FOTO", "IMAGEN", key=True)]))
        self.assertIn("reservada", self.problem([field("_version", key=True)]))

    def test_un_campo_no_es_clave_y_versionado_a_la_vez(self):
        self.assertIn("a la vez", self.problem([field("A", key=True, versioned=True)]))

    def test_campos_inactivos_no_cuentan(self):
        fields = [field("A", key=True, activo=False), field("B")]
        self.assertIn("clave", self.problem(fields))

    def test_validate_configuration_lanza_con_codigo_y_motivo(self):
        with self.assertRaises(vig.TemporalRejection) as caught:
            vig.validate_configuration([field("A")])

        self.assertEqual((caught.exception.code, caught.exception.status_code), (vig.TEMPORAL_CONFIGURATION_INVALID, 400))
        self.assertIn("reason", caught.exception.detail)

    def test_inmutable_tras_crear_la_tabla(self):
        vig.reject_config_change_after_table(False)

        with self.assertRaises(vig.TemporalRejection) as caught:
            vig.reject_config_change_after_table(True)

        self.assertEqual(caught.exception.code, vig.TEMPORAL_CONFIGURATION_IMMUTABLE)

    def test_campo_de_configuracion(self):
        self.assertTrue(vig.field_is_configuration(field("A", key=True)))
        self.assertTrue(vig.field_is_configuration(field("A", versioned=True)))
        self.assertFalse(vig.field_is_configuration(field("A")))
        self.assertFalse(vig.field_is_configuration(None))


class ActualView(unittest.TestCase):
    PHYSICAL = ["registro_id", "_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta", "ID", "AGENCIA", "OLD", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]
    FIELDS = [field("ID", key=True, orden=1), field("AGENCIA", versioned=True, orden=2), field("OLD", orden=3, activo=False)]
    LABELS = {"managed_by": "catalog-manager", "catalogo_id": "c1"}

    def columns(self):
        return av.visible_columns(self.FIELDS, self.PHYSICAL, tv.TECHNICAL_COLUMNS)

    def test_predicado_es_por_fecha_en_hermosillo_y_no_hasta_is_null(self):
        self.assertIn("CURRENT_DATE('America/Hermosillo')", av.IN_FORCE_PREDICATE)
        self.assertEqual(av.IN_FORCE_PREDICATE.count("CURRENT_DATE('America/Hermosillo')"), 2)
        self.assertIn("`_vigencia_desde` <= CURRENT_DATE", av.IN_FORCE_PREDICATE)
        self.assertIn("`_vigencia_hasta` IS NULL OR CURRENT_DATE('America/Hermosillo') < `_vigencia_hasta`", av.IN_FORCE_PREDICATE)

    def test_columnas_explicitas_con_tecnicas_e_internas_y_sin_campos_inactivos(self):
        self.assertEqual(
            self.columns(),
            ["registro_id", "_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta", "ID", "AGENCIA", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"],
        )

    def test_plan_sobre_la_tabla(self):
        plan = av.build_actual_plan("p", "d", "t", self.columns(), False, self.LABELS)

        self.assertEqual(plan.view_ref, "p.d.t__actual")
        self.assertEqual(plan.table_ref, "p.d.t")
        self.assertIn("FROM `p.d.t`\nWHERE", plan.select_sql)
        self.assertNotIn("SELECT *", plan.select_sql.upper().replace("SELECT\n", "SELECT"))
        self.assertTrue(plan.ddl.startswith("CREATE OR REPLACE VIEW `p.d.t__actual`"))

    def test_con_calculados_la_fuente_es_calc_y_no_hay_otras_vistas(self):
        plan = av.build_actual_plan("p", "d", "t", self.columns() + ["CALC"], True, self.LABELS)

        self.assertEqual(plan.table_ref, "p.d.t__calc")
        self.assertIn("FROM `p.d.t__calc`", plan.select_sql)
        self.assertEqual(plan.view_ref, "p.d.t__actual")
        self.assertNotIn("actual_calc", plan.ddl.lower())
        self.assertNotIn("current_calc", plan.ddl.lower())

    def test_firma_cambia_con_columnas_y_con_la_fuente(self):
        base = av.build_actual_plan("p", "d", "t", self.columns(), False, self.LABELS).signature
        self.assertNotEqual(base, av.build_actual_plan("p", "d", "t", self.columns() + ["X"], False, self.LABELS).signature)
        self.assertNotEqual(base, av.build_actual_plan("p", "d", "t", self.columns(), True, self.LABELS).signature)
        self.assertEqual(base, av.build_actual_plan("p", "d", "t", self.columns(), False, self.LABELS).signature)

    def test_etiquetas_de_propiedad_distintas_a_las_de_calc(self):
        plan = av.build_actual_plan("p", "d", "t", self.columns(), False, self.LABELS)
        labels = dict(plan.labels)

        self.assertEqual(labels["resource_type"], av.RESOURCE_TYPE_ACTUAL)
        self.assertNotEqual(av.RESOURCE_TYPE_ACTUAL, cv.RESOURCE_TYPE_VIEW)
        self.assertEqual(labels["catalogo_id"], "c1")

    def test_propiedad(self):
        class V:
            def __init__(self, labels, table_type="VIEW"):
                self.labels, self.table_type = labels, table_type

        mine = {"managed_by": "catalog-manager", "catalogo_id": "c1", "resource_type": "current-view"}
        self.assertTrue(av.is_owned_actual_view(V(mine), "C1"))
        self.assertFalse(av.is_owned_actual_view(V(dict(mine, catalogo_id="c2")), "c1"))
        self.assertFalse(av.is_owned_actual_view(V(dict(mine, resource_type="calculated-view")), "c1"), "una vista __calc no es una __actual")
        self.assertFalse(av.is_owned_actual_view(V(mine, "TABLE"), "c1"))
        self.assertFalse(av.is_owned_actual_view(V({}), "c1"))

    def test_sin_columnas_de_vigencia_es_un_error_claro(self):
        with self.assertRaises(cv.CalculatedViewError):
            av.build_actual_plan("p", "d", "t", ["registro_id", "ID"], False, self.LABELS)

        with self.assertRaises(cv.CalculatedViewError):
            av.visible_columns(self.FIELDS, ["ID"], tv.TECHNICAL_COLUMNS)

    def test_nombres_de_recurso_validados(self):
        for bad in ("a.b", "x y", "", "`x"):
            with self.assertRaises(Exception):
                av.actual_ref("p", "d", bad)

    def test_calc_conserva_las_columnas_tecnicas_solo_en_catalogos_historicos(self):
        fields = [dict(field("ID", orden=1), calculado=False), dict(field("CALC", orden=2), calculado=True, calculo={"v": 1, "op": "CONCAT", "args": [{"field": "id"}, {"sep": " "}, {"field": "id"}]})]
        historic = cv.build_view_plan("p", "d", "t", fields, self.PHYSICAL, self.LABELS, technical_columns=tv.TECHNICAL_COLUMNS)
        normal = cv.build_view_plan("p", "d", "t", fields, ["registro_id", "ID", "fecha_creacion"], self.LABELS)

        self.assertEqual(historic.columns[:5], ("registro_id", "_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta"))
        self.assertNotIn("_entidad_id", normal.columns, "un catalogo normal no cambia")


class Sql(unittest.TestCase):
    T = "`p.d.t`"
    LOCK = "`p.m.catalogos`"
    COLS, NAMES = ["`ID`", "`AGENCIA`"], ["@field_0", "@field_1"]

    def test_cambio_es_una_transaccion_con_update_condicional_y_asserts(self):
        script = sql.change_script(self.T, self.COLS, self.NAMES)

        self.assertIn("BEGIN TRANSACTION;", script)
        self.assertTrue(script.rstrip().endswith("COMMIT TRANSACTION;"))
        self.assertIn("`_version` = @expected_version AND `_vigencia_hasta` IS NULL AND `_vigencia_desde` < @effective_date", script)
        self.assertIn("ASSERT n = 1 AS 'VIGENCIA_CONFLICT'", script)
        self.assertIn("'OPEN_COUNT'", script)
        self.assertIn("'EMPTY_RANGE'", script)
        self.assertIn("'OVERLAP'", script)
        self.assertLess(script.index("UPDATE"), script.index("INSERT"), "primero se cierra y despues se inserta")
        self.assertIn("@expected_version + 1", script)
        self.assertNotIn("MERGE", script.upper())

    def test_el_nombre_del_assert_es_reconocible_por_el_clasificador(self):
        for script in (sql.change_script(self.T, self.COLS, self.NAMES), sql.reactivate_script(self.T, self.COLS, self.NAMES), sql.create_script(self.T, self.COLS, self.NAMES, ["`ID` IS NOT DISTINCT FROM @key_0"], self.LOCK)):
            for name in re.findall(r"AS '([A-Z_]+)'", script):
                self.assertEqual(tv.classify_engine_error(f"assertion failed {name}"), tv.ENGINE_CONFLICT, name)
                self.assertIn(name, tv.ASSERT_NAMES)

    def test_alta_bloquea_la_fila_del_catalogo_y_asegura_clave_unica(self):
        script = sql.create_script(self.T, self.COLS, self.NAMES, ["`ID` IS NOT DISTINCT FROM @key_0"], self.LOCK)

        self.assertLess(script.index(f"UPDATE {self.LOCK}"), script.index("INSERT"))
        self.assertIn("WHERE `catalogo_id` = @catalogo_id", script)
        self.assertIn("COUNT(DISTINCT `_entidad_id`)", script)
        self.assertIn("AS 'ENTITY_EXISTS'", script)
        self.assertIn("VALUES (@new_registro_id, @entidad_id, 1, @effective_date, NULL", script)
        self.assertNotIn("MERGE", script.upper())

    def test_reingreso_toca_la_ultima_version_de_la_entidad_para_serializar(self):
        script = sql.reactivate_script(self.T, self.COLS, self.NAMES)

        self.assertIn("`_version` = @expected_version AND `_vigencia_hasta` IS NOT NULL", script)
        self.assertLess(script.index("UPDATE"), script.index("INSERT"))
        self.assertIn("@new_version", script)
        self.assertIn("'VERSION_DUPLICATE'", script)

    def test_baja_es_una_sola_sentencia_condicionada(self):
        statement = sql.close_statement(self.T)

        self.assertTrue(statement.startswith("UPDATE"))
        self.assertIn("`_vigencia_hasta` = @hasta_date", statement)
        self.assertIn("`_version` = @expected_version AND `_vigencia_hasta` IS NULL AND `_vigencia_desde` < @hasta_date", statement)
        self.assertNotIn("INSERT", statement)
        self.assertNotIn("DELETE", statement.upper())

    def test_nunca_se_borra_fisicamente(self):
        for text in (sql.change_script(self.T, self.COLS, self.NAMES), sql.close_statement(self.T), sql.reactivate_script(self.T, self.COLS, self.NAMES)):
            self.assertNotIn("DELETE", text.upper())

    def test_valores_y_fechas_van_parametrizados(self):
        script = sql.change_script(self.T, self.COLS, self.NAMES)

        for param in ("@entidad_id", "@expected_version", "@effective_date", "@new_registro_id", "@usuario", "@field_0"):
            self.assertIn(param, script)

        self.assertNotRegex(script.replace("DATE '9999-12-31'", ""), r"'\d{4}-\d{2}-\d{2}'")      # solo el centinela de "sin fin" es un literal de fecha

    def test_columnas_tecnicas_en_el_ddl(self):
        self.assertEqual(
            dict(sql.TECHNICAL_DDL),
            {"_entidad_id": "STRING NOT NULL", "_version": "INT64 NOT NULL", "_vigencia_desde": "DATE NOT NULL", "_vigencia_hasta": "DATE"},
        )
        self.assertEqual(tuple(name for name, _ in sql.TECHNICAL_DDL), tv.TECHNICAL_COLUMNS)

    def test_lecturas(self):
        self.assertIn("ORDER BY `_version`", sql.select_versions(self.T))
        self.assertIn("LIMIT 2", sql.select_entities_by_key(self.T, ["`ID` IS NOT DISTINCT FROM @key_0"]))
        self.assertIn("`registro_id` = @registro_id", sql.select_version_by_record(self.T))


if __name__ == "__main__":
    unittest.main()
