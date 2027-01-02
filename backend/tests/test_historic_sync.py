import unittest
from datetime import date
from unittest import mock

from app.services import catalog_vigencia as vig
from app.services import reference_guard, temporal_sql
from app.services.historic_sync import plan_sync
from app.services.temporal_service import temporal_service

FIELDS = [
    {"nombre_campo": "CURP", "etiqueta": "Curp", "tipo": "STRING", "obligatorio": True},
    {"nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING"},
    {"nombre_campo": "PUESTO", "etiqueta": "Puesto", "tipo": "STRING", "obligatorio": True},
    {"nombre_campo": "AGENCIA", "etiqueta": "Agencia", "tipo": "STRING"},
    {"nombre_campo": "FECHA_ALTA", "etiqueta": "Fecha alta", "tipo": "DATE"},
]
TODAY = date(2026, 12, 31)


def version(entity, curp, puesto="Vendedor", agencia="Nissauto", number=1, desde=date(2020, 1, 1), hasta=None):
    return {"registro_id": f"r-{entity}-{number}", "_entidad_id": entity, "_version": number, "_vigencia_desde": desde, "_vigencia_hasta": hasta,
            "CURP": curp, "NOMBRE": f"Persona {curp}", "PUESTO": puesto, "AGENCIA": agencia, "FECHA_ALTA": desde}


def run(rows, versions=(), close_absent="", provided=("CURP", "PUESTO", "AGENCIA", "FECHA_ALTA", "NOMBRE"), effective=TODAY):
    prepared = [(index, {name: values.get(name) for name in (f["nombre_campo"] for f in FIELDS)}, leave) for index, (values, leave) in enumerate(rows, start=2)]

    return plan_sync(fields=FIELDS, provided=set(provided), rows=prepared, versions=list(versions), key_names=["CURP"], versioned_names=["PUESTO"],
                     start_field="FECHA_ALTA", effective=effective, close_absent=close_absent, label_field="NOMBRE")


class PlanSyncTests(unittest.TestCase):
    def test_initial_load_creates_open_and_closed_versions(self):
        plan = run([({"CURP": "A", "PUESTO": "Vendedor", "FECHA_ALTA": "2024-03-01"}, None),
                    ({"CURP": "B", "PUESTO": "Cajera", "FECHA_ALTA": "2024-03-01"}, date(2024, 4, 1))])

        self.assertEqual([], plan["problems"])
        self.assertEqual([(1, date(2024, 3, 1), None), (1, date(2024, 3, 1), date(2024, 4, 2))], [(r["version"], r["desde"], r["hasta"]) for r in plan["rows"]])
        self.assertEqual(2, plan["counts"]["alta"])

    def test_position_change_opens_a_new_version_and_other_changes_are_corrections(self):
        current = [version("e1", "A"), version("e2", "B")]
        plan = run([({"CURP": "a", "PUESTO": "Gerente"}, None), ({"CURP": "B", "PUESTO": "VENDEDOR ", "AGENCIA": "Morelos"}, None)], current)

        self.assertEqual([{"entidad_id": "e1", "version": 1, "hasta": TODAY}], plan["closes"])
        self.assertEqual(("e1", 2, TODAY, "Gerente", "Nissauto"), (lambda r: (r["entidad_id"], r["version"], r["desde"], r["values"]["PUESTO"], r["values"]["AGENCIA"]))(plan["rows"][0]))
        self.assertEqual("Morelos", plan["fixes"][0]["values"]["AGENCIA"])
        self.assertEqual("Vendedor", plan["fixes"][0]["values"]["PUESTO"])          # solo cambian mayusculas y espacios: no es cambio
        self.assertEqual((1, 1), (plan["counts"]["cambio"], plan["counts"]["correccion"]))

    def test_empty_cells_and_missing_columns_keep_the_stored_value(self):
        plan = run([({"CURP": "A", "PUESTO": None}, None)], [version("e1", "A")], provided=("CURP", "PUESTO"))

        self.assertEqual((0, [], [], []), (len(plan["problems"]), plan["rows"], plan["closes"], plan["fixes"]))
        self.assertEqual(1, plan["counts"]["sin_cambios"])

    def test_leave_and_rejoin(self):
        current = [version("e1", "A"), version("e2", "B", hasta=date(2025, 1, 1))]
        plan = run([({"CURP": "A"}, date(2026, 12, 30)), ({"CURP": "B", "FECHA_ALTA": "2026-11-01"}, None)], current)

        self.assertEqual([{"entidad_id": "e1", "version": 1, "hasta": date(2026, 12, 31)}], plan["closes"])
        self.assertEqual((2, date(2026, 11, 1), "2026-11-01"), (plan["rows"][0]["version"], plan["rows"][0]["desde"], plan["rows"][0]["values"]["FECHA_ALTA"]))
        self.assertEqual((1, 1), (plan["counts"]["baja"], plan["counts"]["reingreso"]))

    def test_absent_entries_are_closed_only_when_asked_and_inside_the_scope(self):
        current = [version("e1", "A"), version("e2", "B"), version("e3", "C", agencia="Mitsu Chihuahua")]
        file = [({"CURP": "A", "AGENCIA": "Nissauto"}, None)]

        self.assertEqual([], run(file, current)["closes"])
        self.assertEqual(["e2"], [c["entidad_id"] for c in run(file, current, close_absent="AGENCIA")["closes"]])
        self.assertEqual(["e2", "e3"], [c["entidad_id"] for c in run(file, current, close_absent="*")["closes"]])

    def test_the_whole_file_is_rejected_on_problems(self):
        plan = run([({"CURP": None, "PUESTO": "x"}, None), ({"CURP": "A", "PUESTO": "x"}, None), ({"CURP": "a", "PUESTO": "x"}, None),
                    ({"CURP": "Z"}, None), ({"CURP": "Y", "PUESTO": "x", "FECHA_ALTA": "2026-05-01"}, date(2026, 1, 1))])

        self.assertEqual(4, len(plan["problems"]))
        self.assertIn("se repite", plan["problems"][1])


class SyncScriptTests(unittest.TestCase):
    def test_only_the_parts_with_data_are_written_in_one_transaction(self):
        sql = temporal_sql.sync_script("`p.d.t`", ["`A`"], ["`A`"], "`p.d.c`", has_rows=True, has_closes=False, has_fixes=False)

        self.assertIn("BEGIN TRANSACTION;", sql)
        self.assertIn("INSERT INTO `p.d.t`", sql)
        self.assertNotIn("@closes", sql)
        self.assertNotIn("@fixes", sql)
        full = temporal_sql.sync_script("`p.d.t`", ["`A`"], ["`A`"], "`p.d.c`", has_rows=True, has_closes=True, has_fixes=True)
        self.assertIn("t.`A` = r.f0", full)
        self.assertIn("ARRAY_LENGTH(@closes)", full)


class SyncProtectedCatalogTests(unittest.TestCase):
    """Los catalogos nuevos nacen en modo protegido: la actualizacion por archivo escribe bajo su control; con llave o referencias se rechaza."""

    CAT = "11111111-1111-4111-8111-111111111111"

    def guard_plan(self, **changes):
        base = {"catalog": {"catalogo_id": self.CAT, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t"}, "key": None, "refs": [], "incoming": [],
                "fingerprint": "[]", "historic": True, "has_active_column": False, "state": {"proteccion_estado": reference_guard.PROTECTED, "activo": True}}

        return reference_guard.Plan(**{**base, **changes})

    def write(self, guard_plan):
        ctx = {"catalog": {"catalogo_id": self.CAT}, "normal": FIELDS, "table": "`p.d.t`", "keys": [FIELDS[0]]}
        plan = run([({"CURP": "A", "PUESTO": "Vendedor"}, None)])

        with mock.patch.object(reference_guard, "involved_plan", return_value=guard_plan), mock.patch.object(temporal_service, "_lock_table", return_value="`p.d.c`"), \
             mock.patch.object(temporal_service, "_execute_script") as execute:
            temporal_service.sync_entities(ctx, plan, "u1")

        return execute.call_args

    def test_protected_catalog_writes_under_its_control(self):
        call = self.write(self.guard_plan())

        self.assertIsNotNone(call.kwargs["guard"])
        self.assertIn("REFERENCE_CONFIG_CHANGED", call.args[1])
        self.assertIn("INSERT INTO `p.d.t`", call.args[1])

    def test_unprotected_catalog_writes_without_guard(self):
        self.assertIsNone(self.write(None).kwargs["guard"])

    def test_catalog_with_references_is_rejected(self):
        with self.assertRaises(vig.TemporalRejection):
            self.write(self.guard_plan(refs=[mock.Mock()]))


if __name__ == "__main__":
    unittest.main()
