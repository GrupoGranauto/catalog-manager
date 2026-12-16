"""CAT-LOOKUP etapa 1: integracion con la eliminacion definitiva (A-28) usando el doble con estado de test_catalog_deletion. Sin red.

Con la funcion encendida: (1) un catalogo con referencias entrantes no se elimina y nada se marca ni se borra (P5); (2) la tabla de control del catalogo se elimina DESPUES de la fase
fisica y antes de la fila principal (§27). Apagada y sin metadata migrada: el plan y el orden de siempre; apagada con metadata migrada: protecciones activas.
"""

import unittest
from unittest import mock

import test_catalog_deletion as deletion
from test_catalog_deletion import CAT

from app.config import settings
from app.services import reference_keys as rk
from app.services.catalog_service import catalog_service, deletion_plan
from app.services.reference_key_service import reference_key_service


class ReferenceDeletion(deletion.Base):
    def setUp(self):
        super().setUp()
        self.reference_calls = []
        patchers = [
            mock.patch.object(settings, "reference_keys_enabled", True),
            mock.patch.object(reference_key_service, "assert_catalog_deletable", lambda cid: self.reference_calls.append(("check", cid))),
            # Etapa 2: la marca DELETING de un catalogo INVOLUCRADO va bajo los controles (cubierto en test_reference_guard_structure); aqui el catalogo no esta involucrado.
            mock.patch("app.services.reference_guard.plan_for", return_value=None),
            mock.patch.object(reference_key_service, "delete_catalog_controls",
                              lambda cid, org, emit: self.reference_calls.append(("drop_control", cid, list(self.w.calls))) or True),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_orden_con_la_funcion_encendida(self):
        trace = []
        self.approve(trace=trace)

        self.assertEqual(trace, deletion_plan(True, None, reference_keys=True))
        self.assertEqual(self.reference_calls[0], ("check", CAT))
        _, _, calls_before_drop = self.reference_calls[1]
        self.assertIn("delete_table", calls_before_drop)                                 # despues de la fase fisica
        self.assertIn("delete_children", calls_before_drop)
        self.assertNotIn("delete_parent", calls_before_drop)                             # antes de la fila principal
        self.assertEqual(self.w.calls[-1], "delete_parent")

    def test_referencias_entrantes_bloquean_antes_de_cualquier_cambio(self):
        def in_use(catalog_id):
            raise rk.ReferenceKeyRejection(rk.REFERENCE_IN_USE, count=3)

        trace = []

        with mock.patch.object(reference_key_service, "assert_catalog_deletable", in_use), self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.approve(trace=trace)

        self.assertEqual((caught.exception.status_code, caught.exception.detail["count"]), (409, 3))
        self.assertEqual(self.writes(), [])                                              # ni marca, ni tabla, ni metadata
        self.assertIsNotNone(self.w.row)
        self.assertEqual(trace[-1], "validar_referencias_entrantes")

    def test_apagada_sin_metadata_migrada_no_llama_al_servicio_de_referencias(self):
        with mock.patch.object(settings, "reference_keys_enabled", False), mock.patch("app.services.reference_key_service.schema_present", return_value=False):
            trace = []
            self.approve(trace=trace)

        self.assertEqual(trace, deletion_plan(True, None))
        self.assertEqual(self.reference_calls, [])

    def test_apagada_con_metadata_migrada_conserva_la_proteccion_y_la_limpieza(self):
        """Revision de integridad: el interruptor apagado no omite P5 ni la limpieza del control si la metadata puede contener llaves."""

        with mock.patch.object(settings, "reference_keys_enabled", False), mock.patch("app.services.reference_key_service.schema_present", return_value=True):
            trace = []
            self.approve(trace=trace)

        self.assertEqual(trace, deletion_plan(True, None, reference_keys=True))
        self.assertEqual([call[0] for call in self.reference_calls], ["check", "drop_control"])


if __name__ == "__main__":
    unittest.main()


class FieldGuardsWired(unittest.TestCase):
    """Proteccion de estructura: el campo llave (declarado o reservado) no se desactiva ni cambia de tipo. Las rutas de campos llaman a la guarda (no-op con la funcion apagada)."""

    def test_baja_y_cambio_de_tipo_consultan_la_guarda(self):
        import inspect

        from app.services import catalog_service as mod

        deactivate = inspect.getsource(mod.CatalogService.deactivate_catalog_field)
        update = inspect.getsource(mod.CatalogService.update_catalog_field)

        self.assertIn("reference_key_service.assert_field_change_allowed(catalog_id, campo_id)", deactivate)
        self.assertIn("reference_key_service.assert_field_change_allowed(catalog_id, campo_id)", update)
        self.assertLess(update.index('str(current.get("tipo", "")).upper() != field_type'), update.index("assert_field_change_allowed"))
