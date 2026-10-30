"""Campos calculados, fase 3: constructor PURO de la vista `<tabla>__calc` (calculated_view). Sin BigQuery: solo DDL, columnas, etiquetas y firma.

    python -m unittest discover -s tests -p "test_calculated_view.py" -v
"""

import re
import unittest
from types import SimpleNamespace

from fastapi import HTTPException

from app.services import calculated_fields as cf
from app.services import calculated_view as cv

CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
OWNER = {"managed_by": "catalog-manager", "catalogo_id": CAT}
PHYSICAL = ["registro_id", "NOMBRE", "FECHA_NACIMIENTO", "PRECIO", "CANTIDAD", "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]


def normal(campo_id, nombre, tipo, orden, activo=True):
    return {"campo_id": campo_id, "nombre_campo": nombre, "tipo": tipo, "orden": orden, "activo": activo, "calculado": False, "calculo": None}


def calc(campo_id, nombre, tipo, orden, formula, activo=True):
    return {"campo_id": campo_id, "nombre_campo": nombre, "tipo": tipo, "orden": orden, "activo": activo, "calculado": True, "calculo": formula}


AGE = {"v": 1, "op": "AGE", "args": [{"field": "f-nac"}], "timezone": "America/Hermosillo"}
TOTAL = {"v": 1, "op": "MULTIPLY", "args": [{"field": "f-prec"}, {"field": "f-cant"}]}


def fields():
    return [
        normal("f-nom", "NOMBRE", "STRING", 1),
        normal("f-nac", "FECHA_NACIMIENTO", "DATE", 2),
        calc("f-edad", "EDAD", "INT64", 3, AGE),
        normal("f-prec", "PRECIO", "NUMERIC", 4),
        normal("f-cant", "CANTIDAD", "INT64", 5),
        calc("f-total", "TOTAL", "NUMERIC", 6, TOTAL),
    ]


def plan(field_list=None, physical=None, table="apv"):
    return cv.build_view_plan("proj", "ds", table, field_list if field_list is not None else fields(), physical if physical is not None else PHYSICAL, OWNER)


def select_columns(built):
    return [line.strip().rstrip(",") for line in built.select_sql.splitlines()[1:-1]]


class Names(unittest.TestCase):
    def test_nombre_de_la_vista(self):
        self.assertEqual(cv.view_name("apv"), "apv__calc")
        self.assertEqual(cv.view_ref("proj", "ds", "apv"), "proj.ds.apv__calc")
        self.assertEqual(cv.table_ref("proj", "ds", "apv"), "proj.ds.apv")

    def test_identificadores_invalidos_se_rechazan(self):
        for bad in ("a.b", "a b", "", "x`; DROP TABLE t; --", "a/b", "t\n"):
            with self.assertRaises(HTTPException, msg=repr(bad)):
                cv.view_name(bad)

        with self.assertRaises(HTTPException):
            cv.view_ref("p.roj", "ds", "apv")

        with self.assertRaises(HTTPException):
            cv.view_ref("proj", "d s", "apv")


class Ddl(unittest.TestCase):
    def test_ddl_de_edad_y_total(self):
        built = plan()
        age = cf.render_sql(AGE, fields())
        total = cf.render_sql(TOTAL, fields())

        self.assertEqual(
            built.select_sql,
            "SELECT\n"
            "  `registro_id`,\n"
            "  `NOMBRE`,\n"
            "  `FECHA_NACIMIENTO`,\n"
            f"  {age} AS `EDAD`,\n"
            "  `PRECIO`,\n"
            "  `CANTIDAD`,\n"
            f"  {total} AS `TOTAL`,\n"
            "  `fecha_creacion`,\n"
            "  `fecha_actualizacion`,\n"
            "  `creado_por`,\n"
            "  `actualizado_por`\n"
            "FROM `proj.ds.apv`",
        )
        self.assertTrue(built.ddl.startswith("CREATE OR REPLACE VIEW `proj.ds.apv__calc`\nOPTIONS (labels=["))
        self.assertTrue(built.ddl.endswith("\nAS\n" + built.select_sql))

    def test_aritmetica_usa_safe_y_edad_la_formula_exacta(self):
        sql = plan().ddl

        self.assertIn("SAFE_MULTIPLY(`PRECIO`, CAST(`CANTIDAD` AS NUMERIC)) AS `TOTAL`", sql)
        self.assertIn("DATE_DIFF(CURRENT_DATE('America/Hermosillo'), `FECHA_NACIMIENTO`, YEAR)", sql)
        self.assertIn("INTERVAL DATE_DIFF(", sql)

    def test_nunca_select_estrella(self):
        built = plan()

        self.assertNotRegex(built.select_sql, r"\*")
        self.assertNotRegex(built.ddl, r"SELECT\s+\*")

    def test_los_calculados_aparecen_en_su_posicion_logica(self):
        columns = list(plan().columns)

        self.assertEqual(columns[:7], ["registro_id", "NOMBRE", "FECHA_NACIMIENTO", "EDAD", "PRECIO", "CANTIDAD", "TOTAL"])
        self.assertEqual(columns[7:], ["fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"])

    def test_el_orden_lo_manda_el_campo_orden_no_la_lista(self):
        shuffled = list(reversed(fields()))

        self.assertEqual(plan(shuffled).columns, plan().columns)
        self.assertEqual(plan(shuffled).signature, plan().signature)

    def test_un_calculado_con_orden_menor_va_antes(self):
        reordered = fields()
        reordered[2]["orden"] = 0                                       # EDAD pasa a la primera posicion logica

        self.assertEqual(list(plan(reordered).columns)[:3], ["registro_id", "EDAD", "NOMBRE"])

    def test_un_solo_calculado(self):
        only = [f for f in fields() if f["campo_id"] != "f-total"]
        built = plan(only)

        self.assertIn("AS `EDAD`", built.select_sql)
        self.assertNotIn("TOTAL", built.select_sql)

    def test_varios_calculados(self):
        more = fields() + [calc("f-nc", "NOMBRE_COMPLETO", "STRING", 7, {"v": 1, "op": "CONCAT", "args": [{"field": "f-nom"}, {"sep": " "}, {"field": "f-nac"}]})]

        with self.assertRaises(cv.CalculatedViewError):                 # CONCAT de un DATE no es valido: se rechaza en lugar de generar SQL
            plan(more)

        valid = fields() + [calc("f-nc", "NOMBRE_COMPLETO", "STRING", 7, {"v": 1, "op": "CONCAT", "args": [{"field": "f-nom"}, {"sep": "-"}, {"field": "f-cant"}]})]
        built = plan(valid)

        self.assertEqual(sum(1 for column in select_columns(built) if " AS `" in column), 3)
        self.assertIn("CONCAT(`NOMBRE`, '-', CAST(`CANTIDAD` AS STRING)) AS `NOMBRE_COMPLETO`", built.select_sql)

    def test_sin_campos_calculados_no_hay_vista_que_planear(self):
        with self.assertRaises(cv.CalculatedViewError) as caught:
            plan([f for f in fields() if not f["calculado"]])

        self.assertEqual(caught.exception.code, "no_calculated_fields")

    def test_un_calculado_inactivo_no_cuenta(self):
        with self.assertRaises(cv.CalculatedViewError):
            plan([dict(f, activo=False) if f["calculado"] else f for f in fields()])


class OnlyActiveAndPhysical(unittest.TestCase):
    def test_un_campo_desactivado_no_se_expone(self):
        # NOMBRE desactivado: su columna fisica sigue en la tabla (las columnas nunca se borran) pero la vista no la expone.
        built = plan([dict(f, activo=False) if f["campo_id"] == "f-nom" else f for f in fields()])

        self.assertNotIn("NOMBRE", built.columns)
        self.assertNotIn("`NOMBRE`", built.select_sql)
        self.assertIn("EDAD", built.columns)

    def test_una_dependencia_desactivada_invalida_la_formula(self):
        # CANTIDAD desactivado: TOTAL = PRECIO * CANTIDAD ya no es valida y la vista no se genera con SQL a medias.
        with self.assertRaises(cv.CalculatedViewError) as caught:
            plan([dict(f, activo=False) if f["campo_id"] == "f-cant" else f for f in fields()])

        self.assertEqual(caught.exception.code, "invalid_formula")
    def test_una_columna_fisica_huerfana_no_aparece(self):
        built = plan(physical=PHYSICAL + ["VIEJO_CAMPO", "OTRA_COLUMNA"])

        self.assertNotIn("VIEJO_CAMPO", built.select_sql)
        self.assertNotIn("OTRA_COLUMNA", built.select_sql)

    def test_un_campo_normal_sin_columna_fisica_no_entra(self):
        built = plan(physical=[c for c in PHYSICAL if c != "NOMBRE"])

        self.assertNotIn("`NOMBRE`", built.select_sql)
        self.assertIn("AS `EDAD`", built.select_sql)

    def test_una_dependencia_sin_columna_fisica_es_error_de_sincronizacion(self):
        with self.assertRaises(cv.CalculatedViewError) as caught:
            plan(physical=[c for c in PHYSICAL if c != "FECHA_NACIMIENTO"])

        self.assertEqual(caught.exception.code, "table_out_of_sync")
        self.assertIn("FECHA_NACIMIENTO", str(caught.exception))

    def test_sin_registro_id_no_hay_vista(self):
        with self.assertRaises(cv.CalculatedViewError):
            plan(physical=[c for c in PHYSICAL if c != "registro_id"])

    def test_las_columnas_internas_solo_si_existen(self):
        built = plan(physical=[c for c in PHYSICAL if c not in ("creado_por", "actualizado_por")])

        self.assertNotIn("creado_por", built.select_sql)
        self.assertIn("`fecha_creacion`", built.select_sql)

    def test_el_nombre_de_las_columnas_fisicas_no_distingue_mayusculas(self):
        built = plan(physical=[c.lower() for c in PHYSICAL])

        self.assertEqual(built.columns, plan().columns)

    def test_nombres_repetidos_se_rechazan(self):
        duplicated = fields() + [normal("f-dup", "nombre", "STRING", 9)]

        with self.assertRaises(cv.CalculatedViewError) as caught:
            plan(duplicated)

        self.assertEqual(caught.exception.code, "duplicate_column")


class Signature(unittest.TestCase):
    def test_es_estable(self):
        self.assertEqual(plan().signature, plan().signature)
        self.assertRegex(plan().signature, r"^[0-9a-f]{40}$")

    def test_cambia_si_cambia_la_formula(self):
        changed = fields()
        changed[5]["calculo"] = {"v": 1, "op": "ADD", "args": [{"field": "f-prec"}, {"field": "f-cant"}]}

        self.assertNotEqual(plan(changed).signature, plan().signature)

    def test_cambia_si_cambia_la_zona(self):
        changed = fields()
        changed[2]["calculo"] = dict(AGE, timezone="America/Tijuana")

        self.assertNotEqual(plan(changed).signature, plan().signature)

    def test_cambia_si_se_agrega_o_quita_un_campo_o_una_columna_fisica(self):
        self.assertNotEqual(plan([f for f in fields() if f["campo_id"] != "f-total"]).signature, plan().signature)
        self.assertNotEqual(plan(fields() + [normal("f-x", "EXTRA", "STRING", 9)], PHYSICAL + ["EXTRA"]).signature, plan().signature)
        self.assertNotEqual(plan(physical=[c for c in PHYSICAL if c != "creado_por"]).signature, plan().signature)

    def test_una_columna_fisica_huerfana_no_cambia_la_firma(self):
        self.assertEqual(plan(physical=PHYSICAL + ["VIEJO"]).signature, plan().signature)

    def test_depende_de_la_tabla(self):
        self.assertNotEqual(plan(table="otra").signature, plan().signature)

    def test_la_firma_viaja_en_las_etiquetas(self):
        built = plan()

        self.assertEqual(dict(built.labels)["calc_signature"], built.signature)


class Labels(unittest.TestCase):
    def test_etiquetas_de_propiedad_y_de_tipo(self):
        labels = dict(plan().labels)

        self.assertEqual(labels["managed_by"], "catalog-manager")
        self.assertEqual(labels["catalogo_id"], CAT)
        self.assertEqual(labels["resource_type"], "calculated-view")
        self.assertIn("calc_signature", labels)

    def test_las_etiquetas_estan_en_el_ddl(self):
        ddl = plan().ddl

        for key, value in plan().labels:
            self.assertIn(f'("{key}", "{value}")', ddl)

    def test_la_vista_no_se_confunde_con_una_tabla_fisica(self):
        # La tabla fisica solo lleva managed_by + catalogo_id; la vista ademas resource_type=calculated-view y se reconoce con is_owned_view.
        view = SimpleNamespace(labels=dict(plan().labels), table_type="VIEW")
        table = SimpleNamespace(labels=dict(OWNER), table_type="TABLE")

        self.assertTrue(cv.is_owned_view(view, CAT))
        self.assertFalse(cv.is_owned_view(table, CAT))
        self.assertNotIn("resource_type", table.labels)

    def test_una_vista_ajena_o_de_otro_catalogo_no_es_propia(self):
        labels = dict(plan().labels)

        self.assertFalse(cv.is_owned_view(SimpleNamespace(labels={}, table_type="VIEW"), CAT))
        self.assertFalse(cv.is_owned_view(SimpleNamespace(labels=dict(labels, catalogo_id="bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"), table_type="VIEW"), CAT))
        self.assertFalse(cv.is_owned_view(SimpleNamespace(labels=dict(labels, resource_type="otra-cosa"), table_type="VIEW"), CAT))
        self.assertFalse(cv.is_owned_view(SimpleNamespace(labels=dict(labels, managed_by="otro"), table_type="VIEW"), CAT))
        self.assertFalse(cv.is_owned_view(SimpleNamespace(labels=labels, table_type="TABLE"), CAT))

    def test_etiquetas_invalidas_se_rechazan(self):
        for bad in ({"managed_by": "catalog-manager", "catalogo_id": 'x"]) --'}, {"managed_by": "Catalog Manager", "catalogo_id": CAT}, {"managed_by": "a" * 70}):
            with self.assertRaises(cv.CalculatedViewError):
                cv.build_view_plan("proj", "ds", "apv", fields(), PHYSICAL, bad)


class Injection(unittest.TestCase):
    def test_nombre_de_campo_malicioso_no_llega_al_ddl(self):
        for bad in ("COL`; DROP TABLE t; --", "A B", "x'; --", "n\nSELECT 1"):
            hostile = fields() + [normal("f-bad", bad, "STRING", 9)]

            with self.assertRaises((HTTPException, cv.CalculatedViewError), msg=bad):
                plan(hostile, PHYSICAL + [bad])

    def test_nombre_de_calculado_malicioso(self):
        hostile = fields() + [calc("f-bad", "EDAD`; DROP TABLE t; --", "INT64", 9, AGE)]

        with self.assertRaises((HTTPException, cv.CalculatedViewError)):
            plan(hostile)

    def test_formula_maliciosa_se_rechaza_y_no_genera_ddl(self):
        for formula in (
            {"v": 1, "op": "AGE'); DROP TABLE t; --", "args": [{"field": "f-nac"}]},
            {"v": 1, "op": "AGE", "args": [{"field": "f-nac"}], "timezone": "UTC'); DROP TABLE t; --"},
            {"v": 1, "op": "CONCAT", "args": [{"field": "f-nom"}, {"sep": "'); DROP TABLE t; --"}, {"field": "f-cant"}]},
            {"v": 1, "op": "ADD", "args": [{"field": "f-cant"}, {"number": "1); DROP TABLE t; --"}]},
        ):
            hostile = [f for f in fields() if f["campo_id"] != "f-edad"] + [calc("f-edad", "EDAD", "INT64", 3, formula)]

            with self.assertRaises(cv.CalculatedViewError):
                plan(hostile)

    def test_tabla_proyecto_o_dataset_maliciosos(self):
        for args in (("proj", "ds", "t`; DROP"), ("proj`;", "ds", "t"), ("proj", "ds.x", "t")):
            with self.assertRaises(HTTPException):
                cv.build_view_plan(*args, fields(), PHYSICAL, OWNER)

    def test_el_ddl_solo_contiene_una_sentencia_y_ningun_dml(self):
        ddl = plan().ddl

        self.assertEqual(ddl.count(";"), 0)
        self.assertEqual(len(re.findall(r"(?i)\bCREATE\b", ddl)), 1)
        self.assertNotRegex(ddl, r"(?i)\b(DROP|DELETE|INSERT|UPDATE|TRUNCATE|ALTER|GRANT)\b")
        self.assertNotRegex(ddl, r"--|/\*")


class Purity(unittest.TestCase):
    def test_el_modulo_no_usa_bigquery_ni_la_red(self):
        with open(cv.__file__, encoding="utf-8") as handle:
            source = handle.read()

        imports = "\n".join(line for line in source.splitlines() if re.match(r"\s*(import|from)\s", line))

        for forbidden in ("bigquery", "google", "requests", "catalog_service", "bigquery_service", "HTTPException"):
            self.assertNotIn(forbidden, imports)

        self.assertNotRegex(source, r"(?<![\w.])(eval|exec)\(")

    def test_no_define_ningun_acceso_a_bigquery(self):
        self.assertFalse(hasattr(cv, "bigquery"))
        self.assertFalse(hasattr(cv, "client"))


if __name__ == "__main__":
    unittest.main()
