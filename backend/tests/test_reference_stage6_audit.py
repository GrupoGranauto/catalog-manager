"""CAT-LOOKUP etapa 6: la auditoria de las operaciones de referencias se persiste (INSERT) y archiva (copia append-only) con una fila sanitizada, sin valores de negocio, y un fallo del
INSERT no rompe la operacion ni pierde la copia. Dobles del INSERT y del archivo: NO es BigQuery ni Cloud Logging reales (la persistencia real queda en la matriz DEV).

    python -m unittest tests.test_reference_stage6_audit -v          (desde backend/, con PYTHONPATH=tests)
"""

import json
import unittest
from unittest import mock

with mock.patch("google.cloud.bigquery.Client"):
    from app.services import audit_service as audit_mod
    from app.services.audit_service import AuditAction, Outcome, audit_service

ACTOR = {"usuario_id": "00000000-0000-4000-8000-000000000001", "email": "ana@example.test"}
REFERENCE_ACTIONS = [action for action in AuditAction if action.value.startswith("REFERENCE_")]
BUSINESS_VALUE = "Cliente Confidencial 123"


class ReferenceAudit(unittest.TestCase):
    def emit(self, action, **details):
        rows, archived = [], []

        with mock.patch.object(audit_service, "_write", lambda row, **options: rows.append(row)), mock.patch.object(audit_mod, "emit_archive", lambda row: archived.append(row)):
            saved = audit_service.event(ACTOR, action, **details)

        return saved, rows, archived

    def test_hay_acciones_de_referencias_y_todas_se_persisten_y_archivan(self):
        self.assertGreaterEqual(len(REFERENCE_ACTIONS), 7)

        for action in REFERENCE_ACTIONS:
            with self.subTest(action.value):
                saved, rows, archived = self.emit(action, organization_id="o", catalog_id="c", metadata={"campo_id": "f", "registros": 3})

                self.assertTrue(saved)
                self.assertEqual((len(rows), len(archived)), (1, 1))
                self.assertEqual(rows[0]["accion"], action.value)
                self.assertEqual(rows[0]["usuario_id"], ACTOR["usuario_id"])

    def test_un_rechazo_conserva_codigo_y_conteo_sin_valores_de_negocio(self):
        saved, rows, _ = self.emit(AuditAction.REFERENCE_KEY_WITHDRAWN, outcome=Outcome.REJECTED, status_code=409, organization_id="o", catalog_id="c", metadata={"code": "REFERENCE_IN_USE", "campo_id": "f", "count": 2})
        text = json.dumps(rows[0], default=str)

        self.assertTrue(saved)
        self.assertEqual(rows[0]["resultado"], "REJECTED")
        self.assertIn("REFERENCE_IN_USE", text)
        self.assertNotIn(BUSINESS_VALUE, text)

    def test_el_correo_del_actor_no_se_guarda_en_la_fila(self):
        _, rows, _ = self.emit(AuditAction.REFERENCE_KEY_DECLARED, organization_id="o", catalog_id="c")

        self.assertNotIn(ACTOR["email"], json.dumps(rows[0], default=str))

    def test_si_el_insert_falla_la_operacion_sigue_y_la_copia_append_only_ya_salio(self):
        archived = []

        def broken(row, **options):
            raise RuntimeError("BigQuery no disponible")

        with mock.patch.object(audit_service, "_write", broken), mock.patch.object(audit_mod, "emit_archive", lambda row: archived.append(row)), mock.patch.object(audit_mod, "emit"):
            saved = audit_service.event(ACTOR, AuditAction.REFERENCE_KEY_DECLARED, organization_id="o", catalog_id="c")

        self.assertFalse(saved)
        self.assertEqual(len(archived), 1)


if __name__ == "__main__":
    unittest.main()
