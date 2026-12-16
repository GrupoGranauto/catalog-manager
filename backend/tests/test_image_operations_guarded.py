"""E3.1: la confirmacion de un alta con foto en catalogos con llave o referencias usa su propio script protegido; el fin de la operacion y la auditoria van en ESA misma transaccion. Simulado, sin red.

    python -m unittest discover -s tests -p "test_image_operations_guarded.py" -v
"""

import unittest
from unittest import mock

import reference_stage2_world as stage2
import test_reference_stage2_records as records
from test_reference_stage2_records import D, O, USER

from app.services import image_journal as journal
from app.services import reference_keys as rk
from app.services.audit_service import audit_service
from app.services.catalog_service import catalog_service

ACTOR = {"usuario_id": USER, "email": "u@example.invalid"}


class GuardedConfirm(records.Scenario):
    def setUp(self):
        super().setUp()
        self.operations, self.audit = {}, []
        guards = stage2.FakeClient._run

        def run(client, plan, text, params):
            """Las guardas las evalua el simulador de referencias; aqui, el ultimo paso: fin de la operacion (con su `fence`) y auditoria."""

            result = guards(client, {**plan, "steps": [step for step in plan["steps"] if step["kind"] != "image_operation"]}, text, params)
            steps = [step["kind"] for step in plan["steps"]]

            if "image_operation" in steps:
                self.assertEqual((steps[-1], steps.count("image_operation")), ("image_operation", 1))
                tail = text[text.index("UPDATE `" + journal.table()):]
                self.assertEqual((tail.count("INSERT INTO"), tail.count("RAISE"), tail.rstrip().endswith("COMMIT TRANSACTION;")), (1, 1, True))
                used = set(stage2.re.findall(r"(?<!@)@(\w+)", tail.replace("@@row_count", "")))
                self.assertLessEqual(used, set(params))
                done = [item.struct_values for item in params["img_fin"]]

                for item in done:
                    stored = self.operations[item["id"]]

                    if (stored.fence, stored.estado) != (item["fence"], journal.RESERVED):
                        raise stage2.Rollback(journal.CHECK_FENCE)

                for item in done:
                    self.operations[item["id"]].estado = item["estado"]

                self.audit.append(params["a0_registro_id"])

            return result

        for patcher in (mock.patch.object(stage2.FakeClient, "_run", run), mock.patch.object(journal, "get", lambda identifier: self.operations.get(identifier))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def commit(self, catalog_id, registro_id, data):
        operation = journal.Operation(f"op-{registro_id}", journal.CREATE, "org", catalog_id, USER, registro_id, "h", "/r/", "/r/f/", "foto", f"{registro_id}.png")
        self.operations[operation.operacion_id] = journal.Operation(**operation.__dict__)
        write = catalog_service.prepare_record_insert(catalog_id, data, USER, registro_id)
        self.assertIsNotNone(write["guarded"])
        self.assertNotIn("insert", write)                                     # nunca entra en el INSERT compartido, que no tiene guardas
        row = audit_service.build_row(ACTOR, "CREATE_RECORD", catalog_id=catalog_id, record_id=registro_id)

        return journal.Commit(operation, write, audit_service.insert_parts(row))

    def state(self, registro_id):
        return self.operations[f"op-{registro_id}"].estado

    def test_llave_y_referencia_confirman_registro_operacion_auditoria_y_reserva_juntos(self):
        journal.confirm(self.commit(O, "r-b", {"clave": "B2"}))
        journal.confirm(self.commit(D, "d-1", {"marca": "A1"}))
        self.assertEqual((self.origin_keys(), [r["registro_id"] for r in self.w.rows(D)], self.audit), (["A1", "B2"], ["d-1"], ["r-b", "d-1"]))
        self.assertEqual((self.state("r-b"), self.state("d-1")), (journal.COMMITTED, journal.COMMITTED))
        self.assertIn("B2", [r["llave_normalizada"] for r in self.w.reservations])

    def test_rechazo_de_las_guardas_no_cierra_la_operacion(self):
        repeated, missing = self.commit(O, "r-x", {"clave": "a1"}), self.commit(D, "d-x", {"marca": "A1"})
        self.w.rows(O).clear()
        self.w.add(O, "r-z", clave="A1")
        self.w.rows(O)[0]["clave"] = "A1"

        with self.assertRaises(rk.ReferenceKeyRejection):
            journal.confirm(repeated)

        self.w.rows(O).clear()

        with self.assertRaises(rk.ReferenceKeyRejection):
            journal.confirm(missing)

        self.assertEqual((self.state("r-x"), self.state("d-x"), self.audit, self.w.rows(D)), (journal.RESERVED, journal.RESERVED, [], []))

    def test_relevo_de_otra_ejecucion_no_escribe_el_registro(self):
        late = self.commit(D, "d-2", {"marca": "A1"})
        self.operations["op-d-2"].fence = 2

        with self.assertRaises(journal.FenceLost):
            journal.confirm(late)

        self.assertEqual((self.w.rows(D), self.audit), ([], []))

    def test_abortos_repiten_el_script_sin_duplicar_pasos_ni_parametros(self):
        self.w.aborts = 2
        commit = self.commit(O, "r-c", {"clave": "C3"})
        journal.confirm(commit)
        names = [param.name for param in commit.write["guarded"].params]
        self.assertEqual((len(names), self.audit, self.state("r-c")), (len(set(names)), ["r-c"], journal.COMMITTED))

    def test_un_grupo_mixto_no_mezcla_las_altas_protegidas(self):
        results = journal._confirm_batch([self.commit(O, "r-d", {"clave": "D4"}), self.commit(O, "r-e", {"clave": "d4"}), self.commit(D, "d-3", {"marca": "A1"})])
        self.assertEqual((results[0], results[2]), (True, True))
        self.assertIsInstance(results[1], rk.ReferenceKeyRejection)
        self.assertEqual((self.audit, self.state("r-e")), (["r-d", "d-3"], journal.RESERVED))


if __name__ == "__main__":
    unittest.main()
