"""Campos calculados, fase 1: motor PURO de formulas (validacion, tipos, dependencias y SQL). Sin BigQuery, sin red, sin metadata.

Se comprueba el CONTRATO (estructura del SQL generado, tipos inferidos, errores), no el resultado numerico: ese SQL se valida contra BigQuery en una fase posterior.

    python -m unittest discover -s tests -p "test_calculated_fields.py" -v
"""

import copy
import json
import pathlib
import re
import unittest

from app.services import calculated_fields as cf
from app.services.calculated_fields import CalculatedFieldValidationError

MODULE_SOURCE = (pathlib.Path(__file__).resolve().parent.parent / "app" / "services" / "calculated_fields.py").read_text(encoding="utf-8")


def field(campo_id, nombre, tipo, activo=True, calculado=False):
    return {"campo_id": campo_id, "nombre_campo": nombre, "tipo": tipo, "activo": activo, "calculado": calculado}


FIELDS = [
    field("f-nac", "FECHA_NACIMIENTO", "DATE"),
    field("f-ref", "FECHA_REFERENCIA", "DATE"),
    field("f-dt", "FECHA_HORA", "DATETIME"),
    field("f-ts", "FECHA_TS", "TIMESTAMP"),
    field("f-nom", "NOMBRE", "STRING"),
    field("f-ape", "APELLIDO", "STRING"),
    field("f-cant", "CANTIDAD", "INT64"),
    field("f-uni", "UNIDADES", "INT64"),
    field("f-prec", "PRECIO", "NUMERIC"),
    field("f-foto", "FOTO", "IMAGEN"),
    field("f-act", "ACTIVO_FLAG", "BOOL"),
    field("f-off", "VIEJO", "STRING", activo=False),
    field("f-calc", "EDAD", "INT64", calculado=True),
]

TZ = "America/Hermosillo"
TODAY = f"CURRENT_DATE('{TZ}')"


def formula(op, *args, **extra):
    return {"v": 1, "op": op, "args": list(args), **extra}


def f(campo_id):
    return {"field": campo_id}


def rejected(test, raw, code=None, fields=FIELDS):
    with test.assertRaises(CalculatedFieldValidationError) as caught:
        cf.validate_formula(raw, fields)

    if code is not None:
        test.assertEqual(caught.exception.code, code)

    return caught.exception


class AgeTests(unittest.TestCase):

    def age_sql(self, born, reference=None):
        return (
            f"(DATE_DIFF({reference}, {born}, YEAR) - "
            f"IF(DATE_ADD({born}, INTERVAL DATE_DIFF({reference}, {born}, YEAR) YEAR) > {reference}, 1, 0))"
        )

    def test_edad_de_un_campo_date_usa_la_fecha_actual_en_la_zona_por_defecto(self):
        sql = cf.render_sql(formula("AGE", f("f-nac")), FIELDS)

        self.assertEqual(sql, self.age_sql("`FECHA_NACIMIENTO`", TODAY))
        self.assertEqual(cf.infer_output_type(formula("AGE", f("f-nac")), FIELDS), "INT64")

    def test_la_edad_no_es_solo_date_diff_year(self):
        sql = cf.render_sql(formula("AGE", f("f-nac")), FIELDS)

        # cubre cumpleanos ya ocurrido / pendiente / hoy / 29 de febrero / fecha futura: la resta condicional corrige DATE_DIFF(YEAR)
        self.assertIn("DATE_ADD(`FECHA_NACIMIENTO`, INTERVAL DATE_DIFF(", sql)
        self.assertIn("> CURRENT_DATE(", sql)
        self.assertIn(", 1, 0)", sql)

    def test_convencion_del_29_de_febrero_en_anos_no_bisiestos(self):
        """Documenta la convencion vigente (docs/campos-calculados.md): `DATE_ADD(nacimiento, INTERVAL n YEAR)` de BigQuery ajusta el 29-feb al 28-feb en un ano no
        bisiesto, asi que el aniversario cuenta como CUMPLIDO el 28 de febrero. Fechas fijas (no CURRENT_DATE). Los valores esperados se comprobaron en BigQuery con la
        misma expresion; aqui se modela su semantica (DATE_DIFF YEAR = diferencia de anos de calendario; DATE_ADD YEAR ajusta al ultimo dia del mes) para que un cambio de
        la expresion rompa la prueba."""

        import calendar
        import datetime

        def date_add_years(day, years):
            year = day.year + years

            return datetime.date(year, day.month, min(day.day, calendar.monthrange(year, day.month)[1]))

        def modeled_age(born, reference):
            years = reference.year - born.year

            return years - (1 if date_add_years(born, years) > reference else 0)

        born = datetime.date(2000, 2, 29)
        cases = {
            datetime.date(2023, 2, 27): 22,       # ano no bisiesto: todavia no
            datetime.date(2023, 2, 28): 23,       # ano no bisiesto: cumplido el 28 de febrero
            datetime.date(2023, 3, 1): 23,
            datetime.date(2024, 2, 28): 23,       # ano bisiesto: el cumpleanos real es el 29
            datetime.date(2024, 2, 29): 24,
        }

        for reference, expected in cases.items():
            self.assertEqual(modeled_age(born, reference), expected, msg=str(reference))

        # el SQL generado es exactamente la expresion modelada
        self.assertEqual(
            cf.render_sql(formula("AGE", f("f-nac"), f("f-ref")), FIELDS),
            self.age_sql("`FECHA_NACIMIENTO`", "`FECHA_REFERENCIA`"),
        )

    def test_edad_con_fecha_de_referencia(self):
        sql = cf.render_sql(formula("AGE", f("f-nac"), f("f-ref")), FIELDS)

        self.assertEqual(sql, self.age_sql("`FECHA_NACIMIENTO`", "`FECHA_REFERENCIA`"))
        self.assertNotIn("CURRENT_DATE", sql)

    def test_datetime_se_convierte_a_date(self):
        sql = cf.render_sql(formula("AGE", f("f-dt")), FIELDS)

        self.assertEqual(sql, self.age_sql("DATE(`FECHA_HORA`)", TODAY))

    def test_timestamp_se_convierte_a_date_en_la_zona_de_la_formula(self):
        sql = cf.render_sql(formula("AGE", f("f-ts"), timezone="America/Tijuana"), FIELDS)

        self.assertEqual(sql, self.age_sql("DATE(`FECHA_TS`, 'America/Tijuana')", "CURRENT_DATE('America/Tijuana')"))

    def test_la_zona_queda_explicita_al_normalizar(self):
        self.assertEqual(cf.normalize_formula(formula("AGE", f("f-nac"))), formula("AGE", f("f-nac"), timezone=TZ))
        self.assertEqual(cf.normalize_formula(formula("AGE", f("f-nac"), timezone="UTC"), FIELDS)["timezone"], "UTC")

    def test_null_se_propaga_por_construccion(self):
        # sin IFNULL/COALESCE: un NULL en la fecha da NULL en DATE_DIFF/DATE_ADD y, por tanto, en el resultado
        sql = cf.render_sql(formula("AGE", f("f-nac")), FIELDS)

        self.assertNotIn("IFNULL", sql)
        self.assertNotIn("COALESCE", sql)

    def test_zonas_horarias_validas(self):
        for zone in ("America/Hermosillo", "America/Mexico_City", "America/Argentina/Buenos_Aires", "UTC", "Etc/GMT+5"):
            self.assertEqual(cf.validate_timezone(zone), zone)

    def test_zonas_horarias_invalidas(self):
        for zone in ("", None, 5, "Mexico/Nada", "America", "../etc/passwd", "America/Hermosillo'", "x" * 80, " UTC", "UTC\n", "america/hermosillo"):
            with self.assertRaises(CalculatedFieldValidationError, msg=repr(zone)) as caught:
                cf.validate_timezone(zone)

            self.assertEqual(caught.exception.code, "invalid_timezone")

    def test_age_rechaza_tipos_que_no_son_fecha(self):
        for campo in ("f-nom", "f-cant", "f-prec", "f-foto", "f-act"):
            rejected(self, formula("AGE", f(campo)), "field_type")

    def test_age_no_admite_el_mismo_campo_dos_veces_ni_mas_de_dos(self):
        rejected(self, formula("AGE", f("f-nac"), f("f-nac")), "duplicate_field")
        rejected(self, formula("AGE", f("f-nac"), f("f-ref"), f("f-dt")), "invalid_arguments")
        rejected(self, formula("AGE"), "invalid_arguments")


class YearsMonthsTests(unittest.TestCase):

    def test_texto_de_anos_y_meses_hasta_hoy_o_hasta_otro_campo(self):
        sql = cf.render_sql(formula("YEARS_MONTHS", f("f-nac")), FIELDS)

        self.assertIn(f"DATE_DIFF({TODAY}, `FECHA_NACIMIENTO`, MONTH)", sql)
        self.assertIn("' Año ', ' Años '", sql)
        self.assertIn("' Mes', ' Meses'", sql)
        self.assertEqual(cf.infer_output_type(formula("YEARS_MONTHS", f("f-nac")), FIELDS), "STRING")
        self.assertIn("DATE_DIFF(`FECHA_REFERENCIA`, `FECHA_NACIMIENTO`, MONTH)", cf.render_sql(formula("YEARS_MONTHS", f("f-nac"), f("f-ref")), FIELDS))

    def test_solo_fechas(self):
        rejected(self, formula("YEARS_MONTHS", f("f-nom")), "field_type")
        rejected(self, formula("YEARS_MONTHS"), "invalid_arguments")


class DateDiffTests(unittest.TestCase):

    def test_dos_campos_date_es_fin_menos_inicio(self):
        sql = cf.render_sql(formula("DATE_DIFF", f("f-nac"), f("f-ref")), FIELDS)

        self.assertEqual(sql, "DATE_DIFF(`FECHA_REFERENCIA`, `FECHA_NACIMIENTO`, DAY)")
        self.assertEqual(cf.infer_output_type(formula("DATE_DIFF", f("f-nac"), f("f-ref")), FIELDS), "INT64")

    def test_un_campo_se_compara_contra_hoy(self):
        sql = cf.render_sql(formula("DATE_DIFF", f("f-nac")), FIELDS)

        self.assertEqual(sql, f"DATE_DIFF({TODAY}, `FECHA_NACIMIENTO`, DAY)")

    def test_date_y_datetime_se_normalizan_a_date(self):
        sql = cf.render_sql(formula("DATE_DIFF", f("f-nac"), f("f-dt")), FIELDS)

        self.assertEqual(sql, "DATE_DIFF(DATE(`FECHA_HORA`), `FECHA_NACIMIENTO`, DAY)")

    def test_timestamp_usa_la_zona_de_la_formula(self):
        sql = cf.render_sql(formula("DATE_DIFF", f("f-ts"), timezone="America/Tijuana"), FIELDS)

        self.assertEqual(sql, "DATE_DIFF(CURRENT_DATE('America/Tijuana'), DATE(`FECHA_TS`, 'America/Tijuana'), DAY)")

    def test_misma_conversion_que_age(self):
        age = cf.render_sql(formula("AGE", f("f-ts")), FIELDS)
        diff = cf.render_sql(formula("DATE_DIFF", f("f-ts")), FIELDS)

        self.assertIn("DATE(`FECHA_TS`, 'America/Hermosillo')", age)
        self.assertIn("DATE(`FECHA_TS`, 'America/Hermosillo')", diff)

    def test_tipo_incompatible_y_duplicados(self):
        rejected(self, formula("DATE_DIFF", f("f-nom"), f("f-nac")), "field_type")
        rejected(self, formula("DATE_DIFF", f("f-nac"), f("f-nac")), "duplicate_field")
        rejected(self, formula("DATE_DIFF", f("f-nac"), f("f-ref"), f("f-dt")), "invalid_arguments")

    def test_solo_dias_no_acepta_unidad(self):
        rejected(self, formula("DATE_DIFF", f("f-nac"), f("f-ref"), unit="MONTH"), "unknown_key")
        rejected(self, formula("DATE_DIFF", f("f-nac"), {"unit": "MONTH"}), "unknown_key")

    def test_null_se_propaga(self):
        sql = cf.render_sql(formula("DATE_DIFF", f("f-nac"), f("f-ref")), FIELDS)

        self.assertNotIn("IFNULL", sql)


class ConcatTests(unittest.TestCase):

    def test_dos_campos_sin_separador(self):
        raw = formula("CONCAT", f("f-nom"), f("f-ape"))

        self.assertEqual(cf.render_sql(raw, FIELDS), "CONCAT(`NOMBRE`, `APELLIDO`)")
        self.assertEqual(cf.infer_output_type(raw, FIELDS), "STRING")

    def test_campo_separador_campo(self):
        raw = formula("CONCAT", f("f-nom"), {"sep": " "}, f("f-ape"))

        self.assertEqual(cf.render_sql(raw, FIELDS), "CONCAT(`NOMBRE`, ' ', `APELLIDO`)")

    def test_cinco_partes(self):
        raw = formula("CONCAT", f("f-ape"), {"sep": ", "}, f("f-nom"), {"sep": "-"}, f("f-cant"))

        self.assertEqual(cf.render_sql(raw, FIELDS), "CONCAT(`APELLIDO`, ', ', `NOMBRE`, '-', CAST(`CANTIDAD` AS STRING))")

    def test_mas_de_cinco_partes_se_rechaza(self):
        raw = formula("CONCAT", f("f-nom"), {"sep": " "}, f("f-ape"), {"sep": " "}, f("f-nom"), {"sep": " "})

        rejected(self, raw, "invalid_arguments")

    def test_una_sola_parte_o_un_solo_campo_se_rechaza(self):
        rejected(self, formula("CONCAT", f("f-nom")), "invalid_arguments")
        rejected(self, formula("CONCAT", f("f-nom"), {"sep": " "}), "invalid_arguments")

    def test_todos_los_separadores_permitidos(self):
        for separator, literal in ((" ", "' '"), ("-", "'-'"), ("/", "'/'"), (", ", "', '"), ("", "''")):
            sql = cf.render_sql(formula("CONCAT", f("f-nom"), {"sep": separator}, f("f-ape")), FIELDS)

            self.assertEqual(sql, f"CONCAT(`NOMBRE`, {literal}, `APELLIDO`)")

    def test_separador_no_permitido(self):
        for separator in ("|", "  ", ",", " - ", "'", "\n", "x", None, 5, ["-"]):
            rejected(self, formula("CONCAT", f("f-nom"), {"sep": separator}, f("f-ape")), "invalid_separator")

    def test_por_defecto_un_null_da_null(self):
        raw = formula("CONCAT", f("f-nom"), {"sep": " "}, f("f-ape"))

        self.assertIs(cf.normalize_formula(raw)["null_as_empty"], False)
        self.assertNotIn("IFNULL", cf.render_sql(raw, FIELDS))

    def test_null_as_empty_cambia_null_por_vacio_solo_en_campos(self):
        raw = formula("CONCAT", f("f-nom"), {"sep": " "}, f("f-cant"), null_as_empty=True)

        self.assertEqual(cf.render_sql(raw, FIELDS), "CONCAT(IFNULL(`NOMBRE`, ''), ' ', IFNULL(CAST(`CANTIDAD` AS STRING), ''))")

    def test_null_as_empty_debe_ser_booleano_y_solo_aplica_a_concat(self):
        rejected(self, formula("CONCAT", f("f-nom"), f("f-ape"), null_as_empty="true"), "invalid_arguments")
        rejected(self, formula("CONCAT", f("f-nom"), f("f-ape"), null_as_empty=1), "invalid_arguments")
        rejected(self, formula("ADD", f("f-cant"), f("f-uni"), null_as_empty=True), "unknown_key")

    def test_int64_y_numeric_se_convierten_a_string(self):
        sql = cf.render_sql(formula("CONCAT", f("f-cant"), {"sep": "/"}, f("f-prec")), FIELDS)

        self.assertEqual(sql, "CONCAT(CAST(`CANTIDAD` AS STRING), '/', CAST(`PRECIO` AS STRING))")

    def test_bool_imagen_y_fechas_se_rechazan(self):
        for campo in ("f-act", "f-foto", "f-nac", "f-ts"):
            rejected(self, formula("CONCAT", f("f-nom"), {"sep": " "}, f(campo)), "field_type")

    def test_no_admite_numeros_ni_zona_horaria(self):
        rejected(self, formula("CONCAT", f("f-nom"), {"number": "1"}), "invalid_arguments")
        rejected(self, formula("CONCAT", f("f-nom"), f("f-ape"), timezone=TZ), "unknown_key")


class ArithmeticTests(unittest.TestCase):

    def test_tipos_de_salida(self):
        cases = [
            (formula("ADD", f("f-cant"), f("f-uni")), "INT64"),
            (formula("SUBTRACT", f("f-cant"), f("f-uni")), "INT64"),
            (formula("MULTIPLY", f("f-cant"), f("f-uni")), "INT64"),
            (formula("ADD", f("f-prec"), f("f-cant")), "NUMERIC"),
            (formula("MULTIPLY", f("f-prec"), f("f-cant")), "NUMERIC"),
            (formula("ADD", f("f-cant"), {"number": "5"}), "INT64"),
            (formula("MULTIPLY", f("f-cant"), {"number": "1.16"}), "NUMERIC"),
            (formula("MULTIPLY", f("f-cant"), {"number": "-3"}), "INT64"),
            (formula("DIVIDE", f("f-cant"), f("f-uni")), "NUMERIC"),
            (formula("DIVIDE", f("f-prec"), {"number": "2"}), "NUMERIC"),
        ]

        for raw, expected in cases:
            self.assertEqual(cf.infer_output_type(raw, FIELDS), expected, raw)

    def test_int64_con_int64_sin_conversion(self):
        self.assertEqual(cf.render_sql(formula("ADD", f("f-cant"), f("f-uni")), FIELDS), "SAFE_ADD(`CANTIDAD`, `UNIDADES`)")
        self.assertEqual(cf.render_sql(formula("SUBTRACT", f("f-cant"), f("f-uni")), FIELDS), "SAFE_SUBTRACT(`CANTIDAD`, `UNIDADES`)")
        self.assertEqual(cf.render_sql(formula("MULTIPLY", f("f-cant"), f("f-uni")), FIELDS), "SAFE_MULTIPLY(`CANTIDAD`, `UNIDADES`)")

    def test_numeric_con_int64_convierte_el_entero(self):
        self.assertEqual(cf.render_sql(formula("MULTIPLY", f("f-prec"), f("f-cant")), FIELDS), "SAFE_MULTIPLY(`PRECIO`, CAST(`CANTIDAD` AS NUMERIC))")
        self.assertEqual(cf.render_sql(formula("MULTIPLY", f("f-cant"), f("f-prec")), FIELDS), "SAFE_MULTIPLY(CAST(`CANTIDAD` AS NUMERIC), `PRECIO`)")

    def test_literal_entero_y_decimal(self):
        self.assertEqual(cf.render_sql(formula("ADD", f("f-cant"), {"number": "1"}), FIELDS), "SAFE_ADD(`CANTIDAD`, 1)")
        self.assertEqual(cf.render_sql(formula("ADD", f("f-cant"), {"number": "-1"}), FIELDS), "SAFE_ADD(`CANTIDAD`, (-1))")
        self.assertEqual(cf.render_sql(formula("MULTIPLY", f("f-prec"), {"number": "1.16"}), FIELDS), "SAFE_MULTIPLY(`PRECIO`, NUMERIC '1.16')")
        self.assertEqual(cf.render_sql(formula("MULTIPLY", {"number": "1.16"}, f("f-cant")), FIELDS), "SAFE_MULTIPLY(NUMERIC '1.16', CAST(`CANTIDAD` AS NUMERIC))")
        self.assertEqual(cf.render_sql(formula("ADD", f("f-prec"), {"number": "2"}), FIELDS), "SAFE_ADD(`PRECIO`, NUMERIC '2')")

    def test_literal_se_reimprime_de_forma_canonica(self):
        for written, canonical in (("1.160", "1.16"), ("007", "7"), ("-0", "0"), ("2.0", "2"), ("100.50", "100.5"), (3, "3")):
            normalized = cf.normalize_formula(formula("ADD", f("f-cant"), {"number": written}))

            self.assertEqual(normalized["args"][1], {"number": canonical}, written)

    def test_divide_siempre_numeric_con_safe_divide(self):
        self.assertEqual(
            cf.render_sql(formula("DIVIDE", f("f-cant"), f("f-uni")), FIELDS),
            "SAFE_DIVIDE(CAST(`CANTIDAD` AS NUMERIC), CAST(`UNIDADES` AS NUMERIC))",
        )
        self.assertEqual(cf.render_sql(formula("DIVIDE", f("f-prec"), {"number": "4"}), FIELDS), "SAFE_DIVIDE(`PRECIO`, NUMERIC '4')")

    def test_la_aritmetica_nunca_usa_operadores_que_fallan(self):
        for op in ("ADD", "SUBTRACT", "MULTIPLY", "DIVIDE"):
            sql = cf.render_sql(formula(op, f("f-prec"), f("f-cant")), FIELDS)

            self.assertTrue(sql.startswith("SAFE_"), sql)
            self.assertNotRegex(sql, r"[+*/]|\s-\s")

    def test_literales_invalidos(self):
        for bad in ("abc", "", "1e3", "+1", " 1", "1 ", "1,5", ".5", "5.", "NaN", "Infinity", "1.1234567890", "1" * 30, 1.5, True, None, [], {}):
            rejected(self, formula("ADD", f("f-cant"), {"number": bad}), "invalid_number")

    def test_division_entre_literal_cero_se_rechaza(self):
        rejected(self, formula("DIVIDE", f("f-cant"), {"number": "0"}), "division_by_zero")
        rejected(self, formula("DIVIDE", f("f-cant"), {"number": "0.0"}), "division_by_zero")
        rejected(self, formula("DIVIDE", f("f-cant"), {"number": "-0"}), "division_by_zero")

    def test_dividir_por_un_campo_se_permite_y_da_null_en_runtime(self):
        self.assertTrue(cf.render_sql(formula("DIVIDE", f("f-cant"), f("f-uni")), FIELDS).startswith("SAFE_DIVIDE("))

    def test_exactamente_dos_operandos_y_al_menos_un_campo(self):
        rejected(self, formula("ADD", f("f-cant")), "invalid_arguments")
        rejected(self, formula("ADD", f("f-cant"), f("f-uni"), f("f-prec")), "invalid_arguments")
        rejected(self, formula("ADD", {"number": "1"}, {"number": "2"}), "invalid_arguments")
        rejected(self, formula("ADD", f("f-cant"), {"sep": " "}), "invalid_arguments")

    def test_el_mismo_campo_dos_veces_si_es_valido(self):
        self.assertEqual(cf.render_sql(formula("MULTIPLY", f("f-cant"), f("f-cant")), FIELDS), "SAFE_MULTIPLY(`CANTIDAD`, `CANTIDAD`)")
        self.assertEqual(cf.extract_dependencies(formula("MULTIPLY", f("f-cant"), f("f-cant"))), ("f-cant",))

    def test_tipos_incompatibles(self):
        for campo in ("f-nom", "f-nac", "f-foto", "f-act"):
            rejected(self, formula("MULTIPLY", f("f-cant"), f(campo)), "field_type")


class DependenciesTests(unittest.TestCase):

    def test_dependencias_sin_repetir_y_en_orden(self):
        raw = formula("MULTIPLY", f("f-prec"), f("f-cant"))

        self.assertEqual(cf.extract_dependencies(raw), ("f-prec", "f-cant"))
        self.assertEqual(cf.extract_dependencies(formula("CONCAT", f("f-ape"), {"sep": " "}, f("f-nom"), {"sep": "-"}, f("f-ape"))), ("f-ape", "f-nom"))

    def test_los_literales_no_son_dependencias(self):
        self.assertEqual(cf.extract_dependencies(formula("ADD", f("f-cant"), {"number": "3"})), ("f-cant",))

    def test_la_extraccion_no_necesita_los_campos_pero_valida_la_estructura(self):
        self.assertEqual(cf.extract_dependencies(formula("AGE", f("inexistente"))), ("inexistente",))

        with self.assertRaises(CalculatedFieldValidationError):
            cf.extract_dependencies({"v": 1, "op": "NOPE", "args": []})

    def test_el_objeto_compilado_expone_sus_dependencias(self):
        compiled = cf.validate_formula(formula("MULTIPLY", f("f-prec"), f("f-cant")), FIELDS)

        self.assertEqual(compiled.dependencies, ("f-prec", "f-cant"))
        self.assertEqual(cf.extract_dependencies(compiled), ("f-prec", "f-cant"))
        self.assertEqual(cf.render_sql(compiled), cf.render_sql(formula("MULTIPLY", f("f-prec"), f("f-cant")), FIELDS))
        self.assertEqual(cf.infer_output_type(compiled), "NUMERIC")


class ValidationTests(unittest.TestCase):

    def test_version(self):
        for version in (0, 2, "1", None, 1.0, True, [1]):
            raw = formula("AGE", f("f-nac"))
            raw["v"] = version
            rejected(self, raw, "unsupported_version")

        raw = formula("AGE", f("f-nac"))
        del raw["v"]
        rejected(self, raw, "unsupported_version")

    def test_operacion_inexistente_o_no_permitida(self):
        for op in ("NOPE", "age", "IF", "CASE", "ROUND", "REGEX", "UPPER", "LOWER", "COALESCE", "SQL", "", None, 5, ["AGE"]):
            rejected(self, {"v": 1, "op": op, "args": [f("f-nac")]}, "unknown_operation")

    def test_formula_que_no_es_un_objeto(self):
        for raw in (None, "AGE(x)", 5, [], ["AGE"], True):
            rejected(self, raw, "invalid_formula")

    def test_claves_inesperadas(self):
        rejected(self, formula("AGE", f("f-nac"), extra=1), "unknown_key")
        rejected(self, formula("AGE", {"field": "f-nac", "extra": 1}), "invalid_operand")
        rejected(self, formula("ADD", f("f-cant"), {"literal": "1"}), "unknown_key")
        rejected(self, formula("ADD", f("f-cant"), {}), "invalid_operand")
        rejected(self, formula("ADD", f("f-cant"), {"field": "f-uni", "number": "1"}), "invalid_operand")
        rejected(self, formula("ADD", f("f-cant"), "f-uni"), "invalid_operand")

    def test_args_faltantes_o_mal_formados(self):
        rejected(self, {"v": 1, "op": "AGE"}, "invalid_arguments")
        rejected(self, {"v": 1, "op": "AGE", "args": "f-nac"}, "invalid_arguments")
        rejected(self, {"v": 1, "op": "AGE", "args": None}, "invalid_arguments")
        rejected(self, {"v": 1, "op": "AGE", "args": {"field": "f-nac"}}, "invalid_arguments")

    def test_args_sobrantes(self):
        rejected(self, formula("AGE", f("f-nac"), f("f-ref"), f("f-dt")), "invalid_arguments")
        rejected(self, formula("ADD", f("f-cant"), f("f-uni"), f("f-cant")), "invalid_arguments")
        rejected(self, formula("CONCAT", *[f("f-nom")] * 6), "invalid_arguments")

    def test_campo_inexistente(self):
        rejected(self, formula("AGE", f("no-existe")), "field_not_found")
        rejected(self, formula("AGE", f("f-nac"), f("no-existe")), "field_not_found")

    def test_campo_inactivo(self):
        rejected(self, formula("CONCAT", f("f-nom"), f("f-off")), "field_inactive")

    def test_campo_calculado_como_dependencia(self):
        rejected(self, formula("ADD", f("f-calc"), f("f-cant")), "field_calculated")
        # tambien si solo trae la bandera `calculo` (metadata nueva) y no `calculado`
        with_calculo = FIELDS + [{"campo_id": "f-c2", "nombre_campo": "TOTAL", "tipo": "INT64", "activo": True, "calculo": {"v": 1}}]
        rejected(self, formula("ADD", f("f-c2"), f("f-cant")), "field_calculated", with_calculo)

    def test_campo_imagen_y_bool(self):
        rejected(self, formula("CONCAT", f("f-nom"), f("f-foto")), "field_type")
        rejected(self, formula("ADD", f("f-cant"), f("f-act")), "field_type")

    def test_formula_de_mas_de_2kb(self):
        big = formula("CONCAT", f("f-nom"), f("f-ape"), padding="x" * 3000)
        rejected(self, big, "formula_too_large")
        # incluso con claves permitidas: el tamano se mide primero
        long_id = "i" * 129
        rejected(self, formula("AGE", f(long_id)), "invalid_operand")

    def test_lista_de_campos_invalida(self):
        with self.assertRaises(CalculatedFieldValidationError):
            cf.validate_formula(formula("AGE", f("f-nac")), FIELDS + [field("f-nac", "OTRO", "DATE")])

        with self.assertRaises(CalculatedFieldValidationError):
            cf.validate_formula(formula("AGE", f("f-nac")), [{"nombre_campo": "X", "tipo": "DATE"}])

        with self.assertRaises(CalculatedFieldValidationError):
            cf.infer_output_type(formula("AGE", f("f-nac")))

    def test_la_formula_valida_no_se_modifica(self):
        raw = formula("CONCAT", f("f-nom"), {"sep": " "}, f("f-ape"))
        before = copy.deepcopy(raw)

        cf.validate_formula(raw, FIELDS)
        cf.render_sql(raw, FIELDS)

        self.assertEqual(raw, before)

    def test_timezone_solo_en_operaciones_de_fecha(self):
        rejected(self, formula("ADD", f("f-cant"), f("f-uni"), timezone=TZ), "unknown_key")
        rejected(self, formula("AGE", f("f-nac"), timezone="Mexico/Nada"), "invalid_timezone")
        rejected(self, formula("AGE", f("f-nac"), timezone=""), "invalid_timezone")
        rejected(self, formula("AGE", f("f-nac"), timezone=None), "invalid_timezone")

    def test_nombre_de_campo_del_esquema_no_citable(self):
        broken = [field("f-x", "COL`; DROP TABLE t; --", "DATE")]

        rejected(self, formula("AGE", f("f-x")), "invalid_field_name", broken)

    def test_nombre_de_campo_inexistente_en_el_esquema(self):
        rejected(self, formula("AGE", f("f-x")), "invalid_field_name", [{"campo_id": "f-x", "tipo": "DATE", "activo": True}])


class SecurityTests(unittest.TestCase):

    INJECTIONS = [
        "x'; DROP TABLE t; --",
        "x`; DROP TABLE t; --",
        "') OR 1=1 --",
        "1; SELECT 1",
        "UNION SELECT * FROM secrets",
        "\\'); DELETE FROM t; --",
    ]

    def test_operacion_con_sql(self):
        for text in self.INJECTIONS + ["AGE; DROP", "AGE) --"]:
            rejected(self, {"v": 1, "op": text, "args": [f("f-nac")]}, "unknown_operation")

    def test_timezone_con_sql_o_comillas(self):
        for text in self.INJECTIONS + ["America/Hermosillo'", "America/Hermosillo\"", "UTC'); --"]:
            rejected(self, formula("AGE", f("f-nac"), timezone=text), "invalid_timezone")

    def test_number_con_sql(self):
        for text in self.INJECTIONS:
            rejected(self, formula("ADD", f("f-cant"), {"number": text}), "invalid_number")

    def test_separator_con_sql(self):
        for text in self.INJECTIONS:
            rejected(self, formula("CONCAT", f("f-nom"), {"sep": text}, f("f-ape")), "invalid_separator")

    def test_field_id_inventado_nunca_llega_al_sql(self):
        for text in self.INJECTIONS:
            rejected(self, formula("AGE", f(text)), "field_not_found")

    def test_un_id_valido_no_aparece_en_el_sql_solo_el_nombre_del_esquema(self):
        sql = cf.render_sql(formula("AGE", f("f-nac")), FIELDS)

        self.assertNotIn("f-nac", sql)

    def test_todo_el_texto_del_sql_sale_de_constantes_o_del_esquema(self):
        samples = [
            formula("AGE", f("f-ts"), f("f-ref"), timezone="America/Tijuana"),
            formula("DATE_DIFF", f("f-dt")),
            formula("CONCAT", f("f-nom"), {"sep": ", "}, f("f-ape"), null_as_empty=True),
            formula("MULTIPLY", f("f-prec"), {"number": "-1.16"}),
            formula("DIVIDE", f("f-cant"), f("f-uni")),
        ]

        for raw in samples:
            sql = cf.render_sql(raw, FIELDS)
            # sin comentarios, punto y coma ni comillas dobles; los unicos literales de texto son separadores/zona de listas cerradas
            self.assertNotRegex(sql, r"--|/\*|;|\"")

            for literal in re.findall(r"'([^']*)'", sql):
                self.assertIn(literal, {" ", "-", "/", ", ", "", TZ, "America/Tijuana", "-1.16"})

    def test_el_sql_es_solo_la_expresion(self):
        for raw in (formula("AGE", f("f-nac")), formula("CONCAT", f("f-nom"), f("f-ape")), formula("ADD", f("f-cant"), f("f-uni"))):
            sql = cf.render_sql(raw, FIELDS)

            self.assertNotRegex(sql, r"(?i)\bSELECT\b|\bCREATE\b|\bVIEW\b|\bFROM\b|\bAS\s+`")


class ModulePurityTests(unittest.TestCase):

    def test_el_motor_no_depende_de_http_ni_de_bigquery(self):
        imports = "\n".join(line for line in MODULE_SOURCE.splitlines() if re.match(r"\s*(import|from)\s", line))

        for forbidden in ("fastapi", "HTTPException", "starlette", "bigquery", "google", "catalog_service", "bigquery_service", "requests"):
            self.assertNotIn(forbidden, imports)

        self.assertNotIn("HTTPException(", MODULE_SOURCE)
        self.assertNotIn("raise HTTPException", MODULE_SOURCE)
        self.assertNotIn("status_code", MODULE_SOURCE)

    def test_sin_eval_exec_ni_ejecucion_dinamica(self):
        code = re.sub(r"\"\"\".*?\"\"\"", "", MODULE_SOURCE, flags=re.S)

        # `re.compile(` es legitimo; se prohibe el compile() integrado (y eval/exec) como llamada suelta.
        self.assertNotRegex(code, r"(?<![\w.])(eval|exec|compile)\(")

        for forbidden in ("__import__", "subprocess", "os.system", "pickle"):
            self.assertNotIn(forbidden, code)

    def test_usa_el_quoting_centralizado(self):
        self.assertIn("from app.utils.sql_identifiers import quote_column", MODULE_SOURCE)
        self.assertNotRegex(MODULE_SOURCE, r"f\"`\{")

    def test_constantes_del_contrato(self):
        self.assertEqual(cf.FORMULA_VERSION, 1)
        self.assertEqual(cf.MAX_FORMULA_BYTES, 2048)
        self.assertEqual(cf.MAX_CONCAT_PARTS, 5)
        self.assertEqual(cf.ARITHMETIC_OPERANDS, 2)
        self.assertEqual(cf.DEFAULT_TIMEZONE, "America/Hermosillo")
        self.assertEqual(cf.OPERATIONS, ("AGE", "YEARS_MONTHS", "DATE_DIFF", "CONCAT", "ADD", "SUBTRACT", "MULTIPLY", "DIVIDE", "LOOKUP"))

    def test_el_limite_de_20_campos_por_catalogo_no_pertenece_al_motor(self):
        self.assertFalse(hasattr(cf, "MAX_CALCULATED_FIELDS"))

    def test_la_formula_normalizada_es_json_serializable_y_estable(self):
        raw = formula("CONCAT", f("f-nom"), {"sep": " "}, f("f-ape"))
        normalized = cf.normalize_formula(raw, FIELDS)

        self.assertEqual(json.loads(json.dumps(normalized)), normalized)
        self.assertEqual(cf.normalize_formula(normalized, FIELDS), normalized)


if __name__ == "__main__":
    unittest.main()
