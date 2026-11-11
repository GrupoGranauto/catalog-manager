"""Integridad estructural de un catalogo de objetivos (app/services/objective_integrity.py): modulo PURO. Estas pruebas no usan BigQuery, credenciales, red, FastAPI ni mocks.

    python -m unittest discover -s tests -p "test_objective_integrity.py" -v
"""

import ast
import copy
import itertools
import subprocess
import sys
import unittest
from pathlib import Path
from types import MappingProxyType

from app.services import objective_integrity as oi
from app.services.objective_integrity import ObjectiveField

MODULE = Path(oi.__file__)


def F(tipo, id=None, activo=True, calculado=False):
    return ObjectiveField(tipo=tipo, activo=activo, calculado=calculado, id=id)


def row(tipo, campo_id=None, **extra):
    data = {"tipo": tipo, "campo_id": campo_id}
    data.update(extra)

    return data


MINIMUM = [F("STRING", "s"), F("DATE", "d"), F("NUMERIC", "n")]


class Purity(unittest.TestCase):
    def test_solo_importa_la_biblioteca_estandar(self):
        tree = ast.parse(MODULE.read_text(encoding="utf-8"))
        imported = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])

        self.assertEqual(imported, {"collections", "dataclasses", "types"})

    def test_importarlo_no_carga_fastapi_ni_google_cloud(self):
        code = "import sys; from app.services import objective_integrity; print(any(m == 'fastapi' or m.startswith(('fastapi.', 'google.cloud', 'starlette')) for m in sys.modules))"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=MODULE.parents[2])

        self.assertEqual(result.stdout.strip(), "False", result.stderr)

    def test_no_define_errores_http_ni_codigos_de_negocio_del_cableado(self):
        text = MODULE.read_text(encoding="utf-8")

        for forbidden in ("HTTPException", "fastapi", "bigquery", "OBJECTIVE_REQUIRED_FIELD", "OBJECTIVE_REQUIREMENTS_UNMET", "status_code"):
            self.assertNotIn(forbidden, text)


class BaseRequirements(unittest.TestCase):
    def test_el_minimo_valido_cumple(self):
        result = oi.evaluate_objective_requirements(MINIMUM)

        self.assertTrue(result.is_valid)
        self.assertEqual(dict(result.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})
        self.assertEqual(result.missing_types, ())

    def test_vacio_falta_todo_en_orden(self):
        result = oi.evaluate_objective_requirements([])

        self.assertFalse(result.is_valid)
        self.assertEqual(result.missing_types, ("STRING", "DATE", "NUMERIC"))
        self.assertEqual(dict(result.counts), {"STRING": 0, "DATE": 0, "NUMERIC": 0})

    def test_falta_cada_tipo(self):
        for missing in oi.REQUIRED_TYPES:
            with self.subTest(missing=missing):
                result = oi.evaluate_objective_requirements([item for item in MINIMUM if item.tipo != missing])

                self.assertFalse(result.is_valid)
                self.assertEqual(result.missing_types, (missing,))

    def test_faltan_dos(self):
        self.assertEqual(oi.evaluate_objective_requirements([F("DATE")]).missing_types, ("STRING", "NUMERIC"))
        self.assertEqual(oi.evaluate_objective_requirements([F("NUMERIC")]).missing_types, ("STRING", "DATE"))

    def test_varios_de_cada_tipo_cumplen_y_se_cuentan(self):
        fields = [F("STRING")] * 3 + [F("DATE")] * 2 + [F("NUMERIC")] * 4
        result = oi.evaluate_objective_requirements(fields)

        self.assertTrue(result.is_valid)
        self.assertEqual(dict(result.counts), {"STRING": 3, "DATE": 2, "NUMERIC": 4})

    def test_los_tipos_irrelevantes_ni_cuentan_ni_invalidan(self):
        extras = [F("BOOL"), F("DATETIME"), F("TIMESTAMP"), F("IMAGEN"), F("INT64"), F("FLOAT64"), F("OTRO"), F("")]
        result = oi.evaluate_objective_requirements(MINIMUM + extras)

        self.assertTrue(result.is_valid)
        self.assertEqual(dict(result.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})
        self.assertEqual(oi.evaluate_objective_requirements(extras).missing_types, ("STRING", "DATE", "NUMERIC"))

    def test_cada_tipo_no_requerido_solo_no_cumple_nada(self):
        for kind in ("INT64", "FLOAT64", "BOOL", "DATETIME", "TIMESTAMP", "IMAGEN"):
            with self.subTest(kind=kind):
                self.assertEqual(oi.evaluate_objective_requirements([F(kind)]).missing_types, ("STRING", "DATE", "NUMERIC"))

    def test_int64_no_sustituye_a_numeric(self):
        result = oi.evaluate_objective_requirements([F("STRING"), F("DATE"), F("INT64")])

        self.assertEqual(result.missing_types, ("NUMERIC",))
        self.assertFalse(result.is_valid)

    def test_el_tipo_se_normaliza_a_mayusculas_y_sin_espacios(self):
        self.assertTrue(oi.evaluate_objective_requirements([F("string"), F(" Date "), F("numeric")]).is_valid)

    def test_un_tipo_que_no_es_texto_no_cuenta(self):
        self.assertEqual(oi.evaluate_objective_requirements([F(None), F(5), F(["STRING"])]).missing_types, ("STRING", "DATE", "NUMERIC"))

    def test_result_es_inmutable(self):
        result = oi.evaluate_objective_requirements(MINIMUM)

        self.assertIsInstance(result.counts, MappingProxyType)

        with self.assertRaises(TypeError):
            result.counts["STRING"] = 9

        with self.assertRaises(Exception):
            result.counts = {}                    # dataclass congelada


class ActiveAndCalculated(unittest.TestCase):
    def test_un_campo_inactivo_no_cuenta(self):
        result = oi.evaluate_objective_requirements([F("STRING"), F("DATE"), F("NUMERIC", activo=False)])

        self.assertEqual(result.missing_types, ("NUMERIC",))

    def test_cada_tipo_inactivo_falta(self):
        for kind in oi.REQUIRED_TYPES:
            with self.subTest(kind=kind):
                fields = [F(item.tipo, activo=item.tipo != kind) for item in MINIMUM]

                self.assertEqual(oi.evaluate_objective_requirements(fields).missing_types, (kind,))

    def test_un_inactivo_no_cuenta_aunque_antes_fuera_el_requerido(self):
        self.assertFalse(oi.evaluate_objective_requirements([F("STRING", "a", activo=False), F("DATE"), F("NUMERIC")]).is_valid)

    def test_combinacion_activos_e_inactivos_solo_cuentan_los_activos(self):
        fields = [F("STRING", activo=False), F("STRING"), F("DATE", activo=False), F("DATE", activo=False), F("NUMERIC"), F("NUMERIC", activo=False)]
        result = oi.evaluate_objective_requirements(fields)

        self.assertEqual(dict(result.counts), {"STRING": 1, "DATE": 0, "NUMERIC": 1})
        self.assertEqual(result.missing_types, ("DATE",))

    def test_string_calculado_no_cumple_string(self):
        result = oi.evaluate_objective_requirements([F("DATE"), F("NUMERIC"), F("STRING", calculado=True)])

        self.assertFalse(result.is_valid)
        self.assertEqual(result.missing_types, ("STRING",))

    def test_numeric_calculado_no_cumple_numeric(self):
        result = oi.evaluate_objective_requirements([F("STRING"), F("DATE"), F("NUMERIC", calculado=True)])

        self.assertEqual(result.missing_types, ("NUMERIC",))
        self.assertEqual(dict(result.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 0})

    def test_un_calculado_adicional_no_cambia_nada(self):
        result = oi.evaluate_objective_requirements(MINIMUM + [F("STRING", calculado=True), F("NUMERIC", calculado=True)])

        self.assertTrue(result.is_valid)
        self.assertEqual(dict(result.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_un_calculado_inactivo_no_afecta_nada(self):
        base = oi.evaluate_objective_requirements(MINIMUM)
        with_inactive = oi.evaluate_objective_requirements(MINIMUM + [F("STRING", calculado=True, activo=False)])

        self.assertEqual(dict(with_inactive.counts), dict(base.counts))
        self.assertEqual(oi.evaluate_objective_requirements([F("STRING"), F("DATE"), F("NUMERIC", calculado=True, activo=False)]).missing_types, ("NUMERIC",))

    def test_todos_calculados_no_cumplen_nada(self):
        self.assertEqual(oi.evaluate_objective_requirements([F(kind, calculado=True) for kind in oi.REQUIRED_TYPES]).missing_types, ("STRING", "DATE", "NUMERIC"))


class Adapter(unittest.TestCase):
    def test_filas_de_metadata_con_campo_id_activo_y_calculado(self):
        rows = [
            row("STRING", "1", activo=True, calculado=False),
            row("DATE", "2", activo=True),
            row("NUMERIC", "3", activo=True, calculado=True),
        ]

        self.assertEqual(oi.evaluate_objective_requirements(rows).missing_types, ("NUMERIC",))

    def test_activo_ausente_es_activo(self):
        self.assertTrue(oi.evaluate_objective_requirements([{"tipo": "STRING"}, {"tipo": "DATE"}, {"tipo": "NUMERIC"}]).is_valid)

    def test_una_formula_marca_al_campo_como_calculado_aunque_falte_la_bandera(self):
        fields = [{"tipo": "STRING"}, {"tipo": "DATE"}, {"tipo": "NUMERIC", "calculo": {"v": 1, "op": "ADD"}}]

        self.assertEqual(oi.evaluate_objective_requirements(fields).missing_types, ("NUMERIC",))
        self.assertTrue(oi.evaluate_objective_requirements([{"tipo": "NUMERIC", "calculo": None}, {"tipo": "STRING"}, {"tipo": "DATE"}]).is_valid)

    def test_borradores_con_client_id_o_sin_identificador(self):
        drafts = [{"client_id": "c1", "tipo": "STRING"}, {"client_id": "c2", "tipo": "DATE"}, {"tipo": "NUMERIC"}]

        self.assertTrue(oi.evaluate_objective_requirements(drafts).is_valid)
        self.assertEqual(oi.as_objective_field(drafts[0]).id, "c1")
        self.assertIsNone(oi.as_objective_field(drafts[2]).id)

    def test_los_ids_pueden_ser_de_cualquier_tipo_y_mezclarse(self):
        fields = [{"campo_id": "uuid-1", "tipo": "DATE"}, {"client_id": "c2", "tipo": "DATE"}, {"id": 7, "tipo": "STRING"}, F("NUMERIC", id=("x", 1))]
        result = oi.check_field_removal(fields, "uuid-1")

        self.assertTrue(result.allowed)
        self.assertFalse(oi.check_field_removal(fields, 7).allowed)
        self.assertFalse(oi.check_field_removal(fields, ("x", 1)).allowed)

    def test_un_elemento_que_no_es_campo_es_un_error_de_programacion(self):
        with self.assertRaises(TypeError):
            oi.evaluate_objective_requirements(["STRING"])


class Invariance(unittest.TestCase):
    def test_el_orden_no_importa(self):
        fields = [F("STRING", "a"), F("DATE", "b"), F("NUMERIC", "c"), F("BOOL", "d"), F("DATE", "e", activo=False), F("STRING", "f", calculado=True)]
        reference = oi.evaluate_objective_requirements(fields)

        for permutation in itertools.permutations(fields):
            self.assertEqual(oi.evaluate_objective_requirements(permutation), reference)

    def test_el_orden_tampoco_cambia_la_decision_de_una_operacion(self):
        fields = [F("STRING", "a"), F("DATE", "b"), F("NUMERIC", "c"), F("DATE", "e")]
        reference = oi.check_field_removal(fields, "b")

        for permutation in itertools.permutations(fields):
            result = oi.check_field_removal(permutation, "b")

            self.assertEqual((result.allowed, result.missing_types, result.required_type), (reference.allowed, reference.missing_types, reference.required_type))

    def test_los_nombres_no_importan_solo_el_tipo(self):
        cases = [
            [{"nombre_campo": "AGENCIA", "tipo": "STRING"}, {"nombre_campo": "MES", "tipo": "DATE"}, {"nombre_campo": "OBJETIVO", "tipo": "NUMERIC"}],
            [{"nombre_campo": "SUCURSAL", "tipo": "STRING"}, {"nombre_campo": "FECHA_OBJ", "tipo": "DATE"}, {"nombre_campo": "META", "tipo": "NUMERIC"}],
            [{"nombre_campo": "X123", "tipo": "STRING"}, {"nombre_campo": "FECHA", "tipo": "DATE"}, {"nombre_campo": "MES", "tipo": "NUMERIC"}],
        ]

        for fields in cases:
            with self.subTest(names=[f["nombre_campo"] for f in fields]):
                self.assertTrue(oi.evaluate_objective_requirements(fields).is_valid)

    def test_un_campo_llamado_fecha_o_objetivo_pero_de_otro_tipo_no_cumple(self):
        fields = [{"nombre_campo": "FECHA", "tipo": "STRING"}, {"nombre_campo": "AGENCIA", "tipo": "STRING"}, {"nombre_campo": "OBJETIVO", "tipo": "INT64"}]

        self.assertEqual(oi.evaluate_objective_requirements(fields).missing_types, ("DATE", "NUMERIC"))

    def test_los_ids_no_importan(self):
        a = oi.evaluate_objective_requirements([F("STRING", "x"), F("DATE", "y"), F("NUMERIC", "z")])
        b = oi.evaluate_objective_requirements([F("STRING", 1), F("DATE", None), F("NUMERIC", ("t",))])

        self.assertEqual(a, b)

    def test_determinista(self):
        fields = MINIMUM + [F("BOOL")]

        self.assertEqual(oi.evaluate_objective_requirements(fields), oi.evaluate_objective_requirements(fields))
        self.assertEqual(oi.check_field_removal(fields, "d"), oi.check_field_removal(fields, "d"))


class NoMutation(unittest.TestCase):
    def snapshot(self):
        rows = [row("STRING", "1"), row("DATE", "2", activo=True), row("DATE", "3"), row("NUMERIC", "4", calculado=False), {"client_id": "c9", "tipo": "BOOL"}]

        return rows, copy.deepcopy(rows)

    def test_ninguna_funcion_muta_listas_ni_diccionarios(self):
        rows, original = self.snapshot()
        extra, extra_original = [{"client_id": "n1", "tipo": "STRING"}], [{"client_id": "n1", "tipo": "STRING"}]

        oi.evaluate_objective_requirements(rows)
        oi.evaluate_batch(rows, extra)
        oi.check_field_removal(rows, "2")
        oi.check_field_removal(rows, "1")
        oi.check_type_change(rows, "2", "STRING")
        oi.check_type_change(rows, "4", "INT64", new_calculated=True)
        oi.check_active_change(rows, "3", False)
        oi.protected_fields(rows)

        self.assertEqual(rows, original)
        self.assertEqual(extra, extra_original)

    def test_funciona_con_entradas_inmutables(self):
        rows = tuple(MappingProxyType(item) for item in self.snapshot()[0])

        self.assertTrue(oi.evaluate_objective_requirements(rows).is_valid)
        self.assertTrue(oi.check_field_removal(rows, "2").allowed)

    def test_los_resultados_no_comparten_estado_con_la_entrada(self):
        fields = list(MINIMUM)
        result = oi.evaluate_objective_requirements(fields)
        fields.append(F("STRING", "z"))

        self.assertEqual(dict(result.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_acepta_cualquier_iterable_incluido_un_generador(self):
        self.assertTrue(oi.evaluate_objective_requirements(item for item in MINIMUM).is_valid)
        self.assertTrue(oi.check_field_removal((item for item in MINIMUM + [F("DATE", "d2")]), "d").allowed)


class Removal(unittest.TestCase):
    def state(self, kind, copies):
        others = [item for item in MINIMUM if item.tipo != kind]
        target = [F(kind, f"{kind}-{n}") for n in range(copies)]

        return target + others, target

    def test_uno_de_uno_deniega_para_cada_tipo_requerido(self):
        for kind in oi.REQUIRED_TYPES:
            with self.subTest(kind=kind):
                fields, target = self.state(kind, 1)
                result = oi.check_field_removal(fields, target[0].id)

                self.assertFalse(result.allowed)
                self.assertEqual(result.required_type, kind)
                self.assertEqual(result.reason, oi.REASON_LAST_REQUIRED_FIELD)
                self.assertEqual(result.lost_types, (kind,))
                self.assertEqual(result.missing_types, (kind,))
                self.assertFalse(result.is_valid_after)

    def test_uno_de_dos_y_uno_de_tres_permiten(self):
        for kind in oi.REQUIRED_TYPES:
            for copies in (2, 3):
                with self.subTest(kind=kind, copies=copies):
                    fields, target = self.state(kind, copies)
                    result = oi.check_field_removal(fields, target[0].id)

                    self.assertTrue(result.allowed)
                    self.assertIsNone(result.required_type)
                    self.assertIsNone(result.reason)
                    self.assertEqual(result.lost_types, ())
                    self.assertTrue(result.is_valid_after)

    def test_proteccion_dinamica_dos_date_el_primero_si_el_segundo_ya_no(self):
        fields = [F("STRING", "s"), F("DATE", "A"), F("DATE", "B"), F("NUMERIC", "n")]

        self.assertTrue(oi.check_field_removal(fields, "A").allowed)
        self.assertTrue(oi.check_field_removal(fields, "B").allowed)

        after_a = [item for item in fields if item.id != "A"]

        self.assertFalse(oi.check_field_removal(after_a, "B").allowed)
        self.assertEqual(oi.check_field_removal(after_a, "B").required_type, "DATE")

    def test_eliminar_un_campo_irrelevante_siempre_se_permite(self):
        fields = MINIMUM + [F("BOOL", "b"), F("INT64", "i"), F("IMAGEN", "img"), F("DATETIME", "dt")]

        for target in ("b", "i", "img", "dt"):
            with self.subTest(target=target):
                self.assertTrue(oi.check_field_removal(fields, target).allowed)

    def test_eliminar_un_calculado_se_permite_si_no_afecta_los_requisitos(self):
        fields = MINIMUM + [F("NUMERIC", "calc", calculado=True), F("STRING", "calc2", calculado=True)]

        self.assertTrue(oi.check_field_removal(fields, "calc").allowed)
        self.assertTrue(oi.check_field_removal(fields, "calc2").allowed)

    def test_eliminar_un_inactivo_no_cambia_nada(self):
        fields = MINIMUM + [F("DATE", "old", activo=False)]

        self.assertTrue(oi.check_field_removal(fields, "old").allowed)

    def test_un_campo_inexistente_no_tiene_efecto_estructural(self):
        result = oi.check_field_removal(MINIMUM, "no-existe")

        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, oi.REASON_FIELD_NOT_FOUND)
        self.assertEqual(oi.check_field_removal(MINIMUM, None).reason, oi.REASON_FIELD_NOT_FOUND)

    def test_un_catalogo_incompleto_sigue_editable_pero_no_pierde_lo_que_ya_cumple(self):
        incomplete = [F("STRING", "s"), F("DATE", "d")]                         # falta NUMERIC (se esta configurando)

        self.assertFalse(oi.check_field_removal(incomplete, "s").allowed)
        self.assertFalse(oi.check_field_removal(incomplete, "d").allowed)

        with_extra = incomplete + [F("BOOL", "b")]
        result = oi.check_field_removal(with_extra, "b")

        self.assertTrue(result.allowed)
        self.assertEqual(result.missing_types, ("NUMERIC",), "el faltante previo se informa pero no bloquea")

    def test_eliminar_el_unico_campo_de_un_catalogo_incompleto_se_deniega_por_el_tipo_que_pierde(self):
        result = oi.check_field_removal([F("DATE", "d")], "d")

        self.assertFalse(result.allowed)
        self.assertEqual(result.required_type, "DATE")

    def test_un_calculado_no_protege_al_normal_del_mismo_tipo(self):
        fields = [F("STRING", "s"), F("DATE", "d"), F("NUMERIC", "n"), F("NUMERIC", "c", calculado=True)]

        self.assertFalse(oi.check_field_removal(fields, "n").allowed, "el calculado no cuenta, el normal sigue siendo el ultimo")


class TypeChange(unittest.TestCase):
    def test_unico_date_a_string_o_datetime_se_deniega(self):
        for new_type in ("STRING", "DATETIME", "NUMERIC", "INT64", "TIMESTAMP"):
            with self.subTest(new_type=new_type):
                result = oi.check_type_change(MINIMUM, "d", new_type)

                self.assertFalse(result.allowed)
                self.assertEqual(result.required_type, "DATE")
                self.assertEqual(result.reason, oi.REASON_LAST_REQUIRED_FIELD)

    def test_unico_string_a_date_se_deniega(self):
        result = oi.check_type_change(MINIMUM, "s", "DATE")

        self.assertFalse(result.allowed)
        self.assertEqual(result.required_type, "STRING")

    def test_unico_numeric_a_int64_o_string_se_deniega(self):
        for new_type in ("INT64", "STRING", "FLOAT64"):
            with self.subTest(new_type=new_type):
                result = oi.check_type_change(MINIMUM, "n", new_type)

                self.assertFalse(result.allowed)
                self.assertEqual(result.required_type, "NUMERIC")

    def test_uno_de_dos_date_a_string_se_permite(self):
        fields = MINIMUM + [F("DATE", "d2")]
        result = oi.check_type_change(fields, "d2", "STRING")

        self.assertTrue(result.allowed)
        self.assertEqual(dict(result.requirements.counts), {"STRING": 2, "DATE": 1, "NUMERIC": 1})

    def test_tipo_requerido_al_mismo_tipo_se_permite(self):
        for item in MINIMUM:
            with self.subTest(kind=item.tipo):
                self.assertTrue(oi.check_type_change(MINIMUM, item.id, item.tipo).allowed)

    def test_irrelevante_a_irrelevante_se_permite(self):
        fields = MINIMUM + [F("BOOL", "b")]

        self.assertTrue(oi.check_type_change(fields, "b", "INT64").allowed)
        self.assertTrue(oi.check_type_change(fields, "b", "DATETIME").allowed)

    def test_un_cambio_que_completa_un_requisito_faltante_se_permite(self):
        fields = [F("STRING", "s"), F("DATE", "d"), F("INT64", "i")]
        result = oi.check_type_change(fields, "i", "NUMERIC")

        self.assertTrue(result.allowed)
        self.assertTrue(result.is_valid_after)
        self.assertEqual(result.missing_types, ())

    def test_un_cambio_que_repara_uno_pero_rompe_otro_se_deniega_por_el_que_pierde(self):
        fields = [F("STRING", "s"), F("DATE", "d")]                              # falta NUMERIC
        result = oi.check_type_change(fields, "s", "NUMERIC")

        self.assertFalse(result.allowed)
        self.assertEqual(result.lost_types, ("STRING",))

    def test_normal_requerido_a_calculado_se_deniega_si_rompe_el_requisito(self):
        result = oi.check_type_change(MINIMUM, "n", "NUMERIC", new_calculated=True)

        self.assertFalse(result.allowed)
        self.assertEqual(result.required_type, "NUMERIC")

    def test_normal_a_calculado_se_permite_si_queda_otro_normal(self):
        fields = MINIMUM + [F("NUMERIC", "n2")]

        self.assertTrue(oi.check_type_change(fields, "n2", "NUMERIC", new_calculated=True).allowed)

    def test_calculado_a_normal_puede_completar_un_requisito(self):
        fields = [F("STRING", "s"), F("DATE", "d"), F("NUMERIC", "c", calculado=True)]
        result = oi.check_type_change(fields, "c", "NUMERIC", new_calculated=False)

        self.assertTrue(result.allowed)
        self.assertTrue(result.is_valid_after)

    def test_cambiar_el_tipo_de_un_calculado_no_afecta_los_requisitos(self):
        fields = MINIMUM + [F("STRING", "c", calculado=True)]

        self.assertTrue(oi.check_type_change(fields, "c", "DATE").allowed)
        self.assertEqual(dict(oi.check_type_change(fields, "c", "DATE").requirements.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_un_campo_inactivo_no_cuenta_antes_ni_despues(self):
        fields = MINIMUM + [F("DATE", "old", activo=False)]

        self.assertTrue(oi.check_type_change(fields, "old", "STRING").allowed)
        self.assertEqual(dict(oi.check_type_change(fields, "old", "STRING").requirements.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_el_tipo_nuevo_se_normaliza(self):
        self.assertTrue(oi.check_type_change(MINIMUM + [F("STRING", "s2")], "s2", "date").allowed)
        self.assertEqual(dict(oi.check_type_change(MINIMUM + [F("STRING", "s2")], "s2", "date").requirements.counts)["DATE"], 2)

    def test_campo_inexistente(self):
        self.assertEqual(oi.check_type_change(MINIMUM, "x", "STRING").reason, oi.REASON_FIELD_NOT_FOUND)


class ActiveChange(unittest.TestCase):
    def test_desactivar_el_ultimo_requerido_se_deniega(self):
        for item in MINIMUM:
            with self.subTest(kind=item.tipo):
                result = oi.check_active_change(MINIMUM, item.id, False)

                self.assertFalse(result.allowed)
                self.assertEqual(result.required_type, item.tipo)

    def test_desactivar_uno_de_varios_se_permite(self):
        fields = MINIMUM + [F("DATE", "d2"), F("STRING", "s2"), F("NUMERIC", "n2")]

        for target in ("d", "s", "n", "d2"):
            with self.subTest(target=target):
                self.assertTrue(oi.check_active_change(fields, target, False).allowed)

    def test_activar_un_campo_que_repara_un_requisito_se_permite(self):
        fields = [F("STRING", "s"), F("DATE", "d"), F("NUMERIC", "n", activo=False)]
        result = oi.check_active_change(fields, "n", True)

        self.assertTrue(result.allowed)
        self.assertTrue(result.is_valid_after)

    def test_activar_un_campo_irrelevante_o_calculado_no_cambia_nada(self):
        fields = MINIMUM + [F("BOOL", "b", activo=False), F("NUMERIC", "c", calculado=True, activo=False)]

        self.assertEqual(dict(oi.check_active_change(fields, "b", True).requirements.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})
        self.assertEqual(dict(oi.check_active_change(fields, "c", True).requirements.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_desactivar_un_campo_ya_inactivo_no_tiene_efecto(self):
        fields = MINIMUM + [F("DATE", "old", activo=False)]

        self.assertTrue(oi.check_active_change(fields, "old", False).allowed)

    def test_campo_inexistente(self):
        self.assertEqual(oi.check_active_change(MINIMUM, "x", False).reason, oi.REASON_FIELD_NOT_FOUND)


class Batch(unittest.TestCase):
    def test_vacio_mas_minimo_completo_cumple(self):
        self.assertTrue(oi.evaluate_batch([], [F("STRING"), F("DATE"), F("NUMERIC")]).is_valid)

    def test_vacio_mas_lote_sin_date_falla(self):
        result = oi.evaluate_batch([], [F("STRING"), F("NUMERIC"), F("BOOL")])

        self.assertFalse(result.is_valid)
        self.assertEqual(result.missing_types, ("DATE",))

    def test_vacio_mas_numeric_calculado_falla(self):
        result = oi.evaluate_batch([], [F("STRING"), F("DATE"), F("NUMERIC", calculado=True)])

        self.assertEqual(result.missing_types, ("NUMERIC",))

    def test_vacio_mas_vacio_falla_con_tres_faltantes(self):
        self.assertEqual(oi.evaluate_batch([], []).missing_types, ("STRING", "DATE", "NUMERIC"))

    def test_parcial_mas_lote_que_completa_cumple(self):
        result = oi.evaluate_batch([F("STRING", "s"), F("DATE", "d")], [{"client_id": "c1", "tipo": "NUMERIC"}])

        self.assertTrue(result.is_valid)

    def test_parcial_mas_lote_que_no_completa_falla(self):
        self.assertEqual(oi.evaluate_batch([F("STRING", "s")], [F("BOOL")]).missing_types, ("DATE", "NUMERIC"))

    def test_valido_mas_extras_cumple(self):
        self.assertTrue(oi.evaluate_batch(MINIMUM, [F("BOOL"), F("INT64"), F("STRING"), F("DATE")]).is_valid)

    def test_valido_mas_solo_calculados_extra_cumple(self):
        result = oi.evaluate_batch(MINIMUM, [F("STRING", calculado=True), F("NUMERIC", calculado=True)])

        self.assertTrue(result.is_valid)
        self.assertEqual(dict(result.counts), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_los_borradores_se_aceptan_como_mapeos(self):
        drafts = [{"client_id": "a", "tipo": "STRING", "calculo": None}, {"client_id": "b", "tipo": "DATE"}, {"client_id": "c", "tipo": "NUMERIC", "calculado": False}]

        self.assertTrue(oi.evaluate_batch([], drafts).is_valid)

    def test_el_orden_actual_y_nuevo_se_suman_sin_importar_cual_es_cual(self):
        self.assertEqual(oi.evaluate_batch([F("DATE")], [F("STRING"), F("NUMERIC")]), oi.evaluate_batch([F("STRING"), F("NUMERIC")], [F("DATE")]))


class Protection(unittest.TestCase):
    def test_con_el_minimo_los_tres_son_el_unico_de_su_tipo(self):
        self.assertEqual(oi.protected_fields(MINIMUM), {"s": "STRING", "d": "DATE", "n": "NUMERIC"})

    def test_con_dos_date_ninguno_esta_protegido_al_quitar_uno_el_restante_si(self):
        fields = [F("STRING", "s"), F("DATE", "A"), F("DATE", "B"), F("NUMERIC", "n")]

        self.assertEqual(oi.protected_fields(fields), {"s": "STRING", "n": "NUMERIC"})
        self.assertEqual(oi.protected_fields([item for item in fields if item.id != "A"]), {"s": "STRING", "B": "DATE", "n": "NUMERIC"})

    def test_irrelevantes_calculados_e_inactivos_nunca_estan_protegidos(self):
        fields = MINIMUM + [F("BOOL", "b"), F("STRING", "c", calculado=True), F("DATE", "i", activo=False)]

        self.assertEqual(set(oi.protected_fields(fields)), {"s", "d", "n"})

    def test_un_calculado_no_libera_al_normal(self):
        fields = MINIMUM + [F("STRING", "calc", calculado=True)]

        self.assertEqual(oi.protected_fields(fields)["s"], "STRING")

    def test_vacio_y_sin_identificador(self):
        self.assertEqual(oi.protected_fields([]), {})
        self.assertEqual(oi.protected_fields([F("STRING"), F("DATE"), F("NUMERIC")]), {})

    def test_la_proteccion_es_coherente_con_las_simulaciones(self):
        fields = [F("STRING", "s"), F("DATE", "A"), F("DATE", "B"), F("NUMERIC", "n"), F("BOOL", "b")]
        protected = oi.protected_fields(fields)

        for item in fields:
            with self.subTest(field=item.id):
                self.assertEqual(not oi.check_field_removal(fields, item.id).allowed, item.id in protected)
                self.assertEqual(not oi.check_active_change(fields, item.id, False).allowed, item.id in protected)


class ResultShape(unittest.TestCase):
    def test_los_resultados_son_dataclasses_congeladas_con_las_propiedades_acordadas(self):
        requirements = oi.evaluate_objective_requirements(MINIMUM)
        operation = oi.check_field_removal(MINIMUM, "d")

        for name in ("counts", "missing_types", "is_valid"):
            self.assertTrue(hasattr(requirements, name))

        for name in ("allowed", "requirements", "missing_types", "required_type", "reason", "lost_types", "is_valid_after"):
            self.assertTrue(hasattr(operation, name))

        with self.assertRaises(Exception):
            operation.allowed = True

    def test_un_resultado_permitido_no_trae_motivo_ni_tipo_requerido(self):
        result = oi.check_field_removal(MINIMUM + [F("BOOL", "b")], "b")

        self.assertEqual((result.allowed, result.required_type, result.reason, result.lost_types), (True, None, None, ()))

    def test_ninguna_funcion_lanza_excepciones_de_negocio(self):
        for call in (
            lambda: oi.check_field_removal([], "x"),
            lambda: oi.check_type_change([], "x", "STRING"),
            lambda: oi.check_active_change([], "x", True),
            lambda: oi.evaluate_batch([], []),
            lambda: oi.protected_fields([]),
        ):
            call()


if __name__ == "__main__":
    unittest.main()
