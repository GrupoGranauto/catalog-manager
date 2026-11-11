"""Invariantes y operaciones de versiones por vigencia (H-A): modulo puro, sin BigQuery, FastAPI ni red.

    python -m unittest discover -s tests -p "test_temporal_versions.py" -v
"""

import ast
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.services import temporal_versions as tv
from app.services.temporal_versions import Version

D = date
E = "e1"


def v(version, desde, hasta=None, entity=E):
    return Version(entity, version, desde, hasta)


class Translation(unittest.TestCase):
    def test_baja_inclusiva_a_hasta_exclusivo(self):
        self.assertEqual(tv.hasta_from_baja(D(2026, 3, 14)), D(2026, 3, 15))
        self.assertEqual(tv.baja_from_hasta(D(2026, 3, 15)), D(2026, 3, 14))
        self.assertIsNone(tv.baja_from_hasta(None))

    def test_cruza_fin_de_mes_y_anio(self):
        self.assertEqual(tv.hasta_from_baja(D(2026, 12, 31)), D(2027, 1, 1))
        self.assertEqual(tv.baja_from_hasta(D(2027, 3, 1)), D(2027, 2, 28))
        self.assertEqual(tv.hasta_from_baja(D(2028, 2, 28)), D(2028, 2, 29))      # bisiesto

    def test_ida_y_vuelta(self):
        for day in (D(2026, 1, 1), D(2026, 2, 28), D(2028, 2, 29)):
            self.assertEqual(tv.baja_from_hasta(tv.hasta_from_baja(day)), day)


class InForce(unittest.TestCase):
    def test_semantica_del_join_de_bi(self):
        a = v(1, D(2026, 1, 1), D(2026, 3, 15))
        b = v(2, D(2026, 3, 15))

        self.assertTrue(tv.in_force(a, D(2026, 1, 1)), "desde inclusive")
        self.assertTrue(tv.in_force(a, D(2026, 3, 14)))
        self.assertFalse(tv.in_force(a, D(2026, 3, 15)), "hasta exclusive")
        self.assertTrue(tv.in_force(b, D(2026, 3, 15)))
        self.assertFalse(tv.in_force(b, D(2025, 12, 31)))

    def test_nunca_hay_dos_versiones_en_vigor_el_mismo_dia(self):
        versions = [v(1, D(2026, 1, 1), D(2026, 3, 15)), v(2, D(2026, 3, 15), D(2026, 6, 30)), v(3, D(2026, 9, 1))]
        day = D(2025, 12, 1)

        while day < D(2027, 1, 1):
            self.assertLessEqual(sum(tv.in_force(x, day) for x in versions), 1, day)
            day += timedelta(days=1)

    def test_version_on_con_hueco_y_reingreso(self):
        versions = [v(1, D(2026, 1, 1), D(2026, 7, 1)), v(2, D(2026, 9, 1))]
        self.assertEqual(tv.version_on(versions, D(2026, 2, 1)).version, 1)
        self.assertIsNone(tv.version_on(versions, D(2026, 7, 15)), "hueco: baja")
        self.assertEqual(tv.version_on(versions, D(2026, 9, 1)).version, 2)

    def test_ejemplo_de_la_tarea(self):
        # APV 123: Hermosillo hasta el 31-oct (baja visible), Nogales desde el 1-nov
        versions = [v(1, D(2025, 1, 1), tv.hasta_from_baja(D(2026, 10, 31))), v(2, D(2026, 11, 1))]
        self.assertEqual(tv.version_on(versions, D(2026, 10, 31)).version, 1)
        self.assertEqual(tv.version_on(versions, D(2026, 11, 1)).version, 2)


class Invariants(unittest.TestCase):
    def codes(self, *versions):
        return {p.code for p in tv.validate_versions(versions)}

    def test_validas(self):
        self.assertEqual(self.codes(), set())
        self.assertEqual(self.codes(v(1, D(2026, 1, 1))), set())
        self.assertEqual(self.codes(v(1, D(2026, 1, 1), D(2026, 3, 15)), v(2, D(2026, 3, 15))), set())
        self.assertEqual(self.codes(v(1, D(2026, 1, 1), D(2026, 3, 15)), v(2, D(2026, 3, 15), D(2026, 6, 30))), set(), "baja: 0 abiertas es valido")

    def test_huecos_permitidos(self):
        self.assertEqual(self.codes(v(1, D(2026, 1, 1), D(2026, 6, 30)), v(2, D(2026, 9, 1))), set())

    def test_solapamientos(self):
        self.assertIn(tv.PROBLEM_OVERLAP, self.codes(v(1, D(2026, 1, 1), D(2026, 4, 1)), v(2, D(2026, 3, 1))))
        self.assertIn(tv.PROBLEM_OVERLAP, self.codes(v(1, D(2026, 1, 1), D(2026, 3, 31)), v(2, D(2026, 3, 1), D(2026, 4, 30))))
        # mismo dia = no solapa (rango semiabierto)
        self.assertNotIn(tv.PROBLEM_OVERLAP, self.codes(v(1, D(2026, 1, 1), D(2026, 3, 1)), v(2, D(2026, 3, 1))))

    def test_rango_vacio_o_invertido(self):
        self.assertIn(tv.PROBLEM_EMPTY_RANGE, self.codes(v(1, D(2026, 3, 1), D(2026, 3, 1))))
        self.assertIn(tv.PROBLEM_EMPTY_RANGE, self.codes(v(1, D(2026, 3, 2), D(2026, 3, 1))))

    def test_mas_de_una_abierta(self):
        found = self.codes(v(1, D(2026, 1, 1)), v(2, D(2026, 2, 1)))
        self.assertIn(tv.PROBLEM_MULTIPLE_OPEN, found)
        self.assertIn(tv.PROBLEM_OVERLAP, found)

    def test_la_abierta_debe_ser_la_ultima(self):
        self.assertIn(tv.PROBLEM_OPEN_NOT_LAST, self.codes(v(1, D(2026, 1, 1)), v(2, D(2026, 5, 1), D(2026, 6, 1))))

    def test_numero_de_version(self):
        self.assertIn(tv.PROBLEM_VERSION_SEQUENCE, self.codes(v(1, D(2026, 1, 1), D(2026, 2, 1)), v(3, D(2026, 2, 1))))
        self.assertIn(tv.PROBLEM_VERSION_SEQUENCE, self.codes(v(2, D(2026, 1, 1))))
        self.assertIn(tv.PROBLEM_VERSION_SEQUENCE, self.codes(v(1, D(2026, 1, 1), D(2026, 2, 1)), v(1, D(2026, 2, 1))))

    def test_misma_entidad(self):
        self.assertIn(tv.PROBLEM_MIXED_ENTITY, self.codes(v(1, D(2026, 1, 1), D(2026, 2, 1)), v(2, D(2026, 2, 1), entity="otra")))

    def test_orden_de_entrada_no_importa(self):
        self.assertEqual(self.codes(v(2, D(2026, 3, 15)), v(1, D(2026, 1, 1), D(2026, 3, 15))), set())


class Change(unittest.TestCase):
    HISTORY = [v(1, D(2026, 1, 1), D(2026, 3, 1)), v(2, D(2026, 3, 1))]

    def test_cambio_desde_hoy_y_ejemplo_del_15_de_marzo(self):
        plan = tv.plan_change([v(1, D(2026, 1, 1))], D(2026, 3, 15), 1)

        self.assertIsInstance(plan, tv.Plan)
        self.assertEqual((plan.close_version, plan.close_hasta, plan.expected_version), (1, D(2026, 3, 15), 1))
        self.assertEqual((plan.insert.version, plan.insert.desde, plan.insert.hasta, plan.insert.entidad_id), (2, D(2026, 3, 15), None, E))

    def test_el_resultado_cumple_los_invariantes_y_febrero_conserva_la_agencia_anterior(self):
        plan = tv.plan_change([v(1, D(2026, 1, 1))], D(2026, 3, 15), 1)
        after = [Version(E, 1, D(2026, 1, 1), plan.close_hasta), plan.insert]

        self.assertEqual(tv.validate_versions(after), [])
        self.assertEqual(tv.version_on(after, D(2026, 2, 20)).version, 1)
        self.assertEqual(tv.version_on(after, D(2026, 3, 15)).version, 2)

    def test_futuro_y_pasado_controlado(self):
        self.assertIsInstance(tv.plan_change(self.HISTORY, D(2027, 1, 1), 2), tv.Plan)
        self.assertIsInstance(tv.plan_change(self.HISTORY, D(2026, 3, 2), 2), tv.Plan)

    def test_la_fecha_debe_ser_posterior_al_inicio_de_la_abierta(self):
        for effective in (D(2026, 3, 1), D(2026, 3, 1) - timedelta(days=0)):
            rejection = tv.plan_change(self.HISTORY, effective, 2)
            self.assertEqual(rejection.reason, tv.REJECT_EFFECTIVE_NOT_AFTER_START)

    def test_no_se_inserta_en_historia_cerrada(self):
        for effective in (D(2026, 2, 1), D(2026, 1, 1), D(2026, 1, 15)):
            self.assertEqual(tv.plan_change(self.HISTORY, effective, 2).reason, tv.REJECT_HISTORY_INSERT_NOT_SUPPORTED, effective)

    def test_antes_de_toda_la_historia_no_esta_soportado_pero_no_es_historia_cerrada(self):
        self.assertEqual(tv.plan_change(self.HISTORY, D(2025, 12, 1), 2).reason, tv.REJECT_EFFECTIVE_NOT_AFTER_START)

    def test_expected_version_obsoleto(self):
        self.assertEqual(tv.plan_change(self.HISTORY, D(2026, 6, 1), 1).reason, tv.REJECT_STALE_VERSION)
        self.assertEqual(tv.plan_change(self.HISTORY, D(2026, 6, 1), 9).reason, tv.REJECT_STALE_VERSION)

    def test_entidad_dada_de_baja_usa_reingreso(self):
        closed = [v(1, D(2026, 1, 1), D(2026, 6, 1))]
        self.assertEqual(tv.plan_change(closed, D(2026, 7, 1), 1).reason, tv.REJECT_NO_OPEN_VERSION)

    def test_sin_versiones(self):
        self.assertEqual(tv.plan_change([], D(2026, 1, 1), 1).reason, tv.REJECT_EMPTY_ENTITY)

    def test_limite_de_futuro_opcional(self):
        today = D(2026, 11, 11)
        self.assertEqual(tv.plan_change(self.HISTORY, D(2027, 6, 1), 2, today, max_future_days=30).reason, tv.REJECT_FUTURE_TOO_FAR)
        self.assertIsInstance(tv.plan_change(self.HISTORY, D(2026, 11, 20), 2, today, max_future_days=30), tv.Plan)

    def test_no_muta_la_entrada(self):
        items = list(self.HISTORY)
        tv.plan_change(items, D(2026, 6, 1), 2)
        self.assertEqual(items, self.HISTORY)


class Close(unittest.TestCase):
    def test_baja_inclusiva(self):
        plan = tv.plan_close([v(1, D(2026, 1, 1))], D(2026, 6, 30), 1)

        self.assertEqual((plan.kind, plan.close_version, plan.close_hasta, plan.insert), ("close", 1, D(2026, 7, 1), None))
        self.assertEqual(tv.baja_from_hasta(plan.close_hasta), D(2026, 6, 30))

    def test_el_apv_no_desaparece_del_historico(self):
        plan = tv.plan_close([v(1, D(2026, 1, 1))], D(2026, 6, 30), 1)
        after = [Version(E, 1, D(2026, 1, 1), plan.close_hasta)]

        self.assertEqual(tv.validate_versions(after), [])
        self.assertEqual(tv.version_on(after, D(2026, 6, 30)).version, 1)
        self.assertIsNone(tv.version_on(after, D(2026, 7, 1)))

    def test_baja_el_mismo_dia_de_inicio_es_valida_y_antes_no(self):
        self.assertIsInstance(tv.plan_close([v(1, D(2026, 6, 30))], D(2026, 6, 30), 1), tv.Plan)
        self.assertEqual(tv.plan_close([v(1, D(2026, 6, 30))], D(2026, 6, 29), 1).reason, tv.REJECT_BAJA_BEFORE_START)

    def test_rechazos(self):
        self.assertEqual(tv.plan_close([v(1, D(2026, 1, 1))], D(2026, 6, 1), 2).reason, tv.REJECT_STALE_VERSION)
        self.assertEqual(tv.plan_close([v(1, D(2026, 1, 1), D(2026, 3, 1))], D(2026, 6, 1), 1).reason, tv.REJECT_NO_OPEN_VERSION)
        self.assertEqual(tv.plan_close([], D(2026, 6, 1), 1).reason, tv.REJECT_EMPTY_ENTITY)


class Reactivate(unittest.TestCase):
    CLOSED = [v(1, D(2026, 1, 1), D(2026, 7, 1))]

    def test_reingreso_misma_entidad_con_hueco(self):
        plan = tv.plan_reactivate(self.CLOSED, D(2026, 9, 1))

        self.assertEqual((plan.kind, plan.insert.entidad_id, plan.insert.version, plan.insert.desde, plan.insert.hasta), ("reactivate", E, 2, D(2026, 9, 1), None))
        self.assertEqual(tv.validate_versions(self.CLOSED + [plan.insert]), [])

    def test_reingreso_inmediato_sin_hueco(self):
        plan = tv.plan_reactivate(self.CLOSED, D(2026, 7, 1))
        self.assertEqual(tv.validate_versions(self.CLOSED + [plan.insert]), [])

    def test_rechazos(self):
        self.assertEqual(tv.plan_reactivate(self.CLOSED, D(2026, 6, 30)).reason, tv.REJECT_REACTIVATION_OVERLAPS)
        self.assertEqual(tv.plan_reactivate([v(1, D(2026, 1, 1))], D(2026, 9, 1)).reason, tv.REJECT_ALREADY_OPEN)
        self.assertEqual(tv.plan_reactivate([], D(2026, 9, 1)).reason, tv.REJECT_EMPTY_ENTITY)

    def test_la_entidad_se_conserva_en_cambios_bajas_y_reingresos(self):
        history = [v(1, D(2026, 1, 1))]
        change = tv.plan_change(history, D(2026, 3, 15), 1)
        history = [Version(E, 1, D(2026, 1, 1), change.close_hasta), change.insert]
        close = tv.plan_close(history, D(2026, 6, 30), 2)
        history = [history[0], Version(E, 2, D(2026, 3, 15), close.close_hasta)]
        back = tv.plan_reactivate(history, D(2026, 9, 1))
        history.append(back.insert)

        self.assertEqual({x.entidad_id for x in history}, {E})
        self.assertEqual([x.version for x in history], [1, 2, 3])
        self.assertEqual(tv.validate_versions(history), [])


class Create(unittest.TestCase):
    def test_alta(self):
        plan = tv.plan_create("e9", D(2026, 1, 1))
        self.assertEqual((plan.kind, plan.insert.version, plan.insert.desde, plan.insert.hasta, plan.expected_version), ("create", 1, D(2026, 1, 1), None, None))


class CorrectionVsChange(unittest.TestCase):
    VERSIONED = ["AGENCIA", "GRUPO", "MARCA", "GERENTE"]

    def test_solo_no_versionados_es_correccion(self):
        self.assertEqual(tv.classify_edit(["NOMBRE", "TELEFONO"], self.VERSIONED), tv.EDIT_CORRECTION)

    def test_un_versionado_exige_cambio(self):
        self.assertEqual(tv.classify_edit(["NOMBRE", "AGENCIA"], self.VERSIONED), tv.EDIT_VERSIONED_CHANGE)
        self.assertEqual(tv.classify_edit(["agencia"], self.VERSIONED), tv.EDIT_VERSIONED_CHANGE, "sin distinguir mayusculas")

    def test_sin_campos_versionados_configurados_todo_es_correccion(self):
        self.assertEqual(tv.classify_edit(["AGENCIA"], []), tv.EDIT_CORRECTION)

    def test_campos_cambiados(self):
        self.assertEqual(tv.changed_fields({"A": 1, "B": 2}, {"A": 1, "B": 3, "C": 4}), ["B", "C"])
        self.assertEqual(tv.changed_fields({"A": 1}, {}), [])


class BusinessKey(unittest.TestCase):
    def test_clave_simple_y_compuesta(self):
        self.assertEqual(tv.business_key({"ID": " 123 ", "NOMBRE": "x"}, ["ID"]), ("123",))
        self.assertEqual(tv.business_key({"A": 1, "B": "z"}, ["A", "B"]), (1, "z"))

    def test_nunca_vacia(self):
        for values in ({}, {"ID": None}, {"ID": ""}, {"ID": "   "}):
            self.assertEqual(tv.business_key(values, ["ID"]).reason, tv.REJECT_BUSINESS_KEY_EMPTY, values)

        self.assertEqual(tv.business_key({"A": 1}, ["A", "B"]).reason, tv.REJECT_BUSINESS_KEY_EMPTY)
        self.assertEqual(tv.business_key({"A": 1}, []).reason, tv.REJECT_BUSINESS_KEY_EMPTY)

    def test_el_cero_es_una_clave_valida(self):
        self.assertEqual(tv.business_key({"ID": 0}, ["ID"]), (0,))


class TechnicalColumns(unittest.TestCase):
    def test_nombres(self):
        self.assertEqual(tv.TECHNICAL_COLUMNS, ("_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta"))

    def test_reconocimiento_sin_distinguir_mayusculas(self):
        for name in ("_entidad_id", "_VERSION", "_Vigencia_Desde", "_vigencia_hasta"):
            self.assertTrue(tv.is_technical_column(name), name)

        for name in ("VERSION", "ENTIDAD_ID", "vigencia_desde", "_6M_B", "", None, 5):
            self.assertFalse(tv.is_technical_column(name), repr(name))

    def test_la_gramatica_actual_de_campos_ya_impide_crearlos(self):
        from app.utils.sql_identifiers import FIELD_NAME

        for name in tv.TECHNICAL_COLUMNS:
            self.assertIsNone(FIELD_NAME.fullmatch(name), name)


class EngineErrors(unittest.TestCase):
    def test_clasificacion_con_los_mensajes_observados_en_el_spike(self):
        self.assertEqual(tv.classify_engine_error("400 VIGENCIA_CONFLICT; reason: invalidQuery"), tv.ENGINE_CONFLICT)
        self.assertEqual(tv.classify_engine_error("Assertion failed: OVERLAP"), tv.ENGINE_CONFLICT)
        self.assertEqual(tv.classify_engine_error("OPEN_COUNT"), tv.ENGINE_CONFLICT)
        self.assertEqual(tv.classify_engine_error("EMPTY_RANGE"), tv.ENGINE_CONFLICT)
        self.assertEqual(tv.classify_engine_error("Could not serialize access to table x due to concurrent update"), tv.ENGINE_SERIALIZATION)
        self.assertEqual(tv.classify_engine_error("Quota exceeded"), tv.ENGINE_OTHER)
        self.assertEqual(tv.classify_engine_error(""), tv.ENGINE_OTHER)
        self.assertEqual(tv.classify_engine_error(None), tv.ENGINE_OTHER)

    def test_un_conflicto_de_negocio_nunca_se_reintenta(self):
        self.assertNotEqual(tv.classify_engine_error("VIGENCIA_CONFLICT could not serialize"), tv.ENGINE_SERIALIZATION)


class Purity(unittest.TestCase):
    def test_no_importa_infraestructura(self):
        tree = ast.parse(Path(tv.__file__).read_text(encoding="utf8"))
        imported = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])

        self.assertFalse(imported & {"google", "fastapi", "requests", "httpx", "urllib", "socket", "app", "pydantic"}, imported)


if __name__ == "__main__":
    unittest.main()
