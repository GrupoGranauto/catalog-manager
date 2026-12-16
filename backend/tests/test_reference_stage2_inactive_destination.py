"""CAT-LOOKUP etapa 2 (R14): un destino DESACTIVADO no bloquea las escrituras de su origen y sus referencias siguen contando. Todo SIMULADO."""

import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from reference_stage2_world import StageTwoBase, cid

from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services.catalog_service import catalog_service
from app.services.temporal_service import temporal_service

USER = "u-1"
O, D, H = cid(1), cid(2), cid(5)


class Base(StageTwoBase):
    """O: Normal con llave (A1 usada por D, B1 libre). D: destino con el campo REFERENCIA `marca`."""

    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave", extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.field = self.w.reference(D, O, "marca")

        for registro_id, value in (("r-a", "A1"), ("r-b", "B1")):
            self.w.add(O, registro_id, clave=value, nombre=value)
            self.w.reserve(O, value, registro_id)

        self.w.add(D, "d-1", marca="A1")

    def deactivate(self, catalog_id=D):
        self.w.catalogs[catalog_id]["activo"] = False

    def update(self, registro_id, **data):
        return catalog_service.update_record(O, registro_id, data, USER)

    def keys(self):
        return sorted(row["clave"] for row in self.w.rows(O))

    def assertWritesAllowed(self):
        catalog_service.create_record(O, {"clave": "C1", "nombre": "Tres"}, USER)
        self.update("r-a", clave="A1", nombre="Otro")
        self.update("r-b", clave="B2")

        self.assertEqual(self.keys(), ["A1", "B2", "C1"])

    def assertReferencedKeyProtected(self):
        before = self.keys()

        self.assertRejected(rk.REFERENCE_IN_USE, lambda: self.update("r-a", clave="Z9"))
        self.assertEqual((self.keys(), self.w.rows(D)[0]["marca"]), (before, "A1"))


class ActiveDestination(Base):
    def test_escrituras_permitidas_y_llave_usada_protegida(self):
        self.assertReferencedKeyProtected()
        self.assertWritesAllowed()


class InactiveDestination(Base):
    def setUp(self):
        super().setUp()
        self.deactivate()

    def test_el_simulador_imita_al_servicio_real(self):
        with self.assertRaises(Exception) as caught:
            catalog_service.get_catalog(D)

        self.assertEqual(getattr(caught.exception, "status_code", None), 404)
        self.assertFalse(catalog_service.get_catalog_row_any_status(D)["activo"])

    def test_el_origen_escribe_con_normalidad(self):
        self.assertWritesAllowed()

    def test_su_referencia_sigue_protegiendo_la_llave(self):
        self.assertReferencedKeyProtected()

    def test_reactivar_el_destino_no_deja_referencias_colgantes(self):
        self.assertReferencedKeyProtected()
        self.w.catalogs[D]["activo"] = True

        catalog_service.create_record(D, {"marca": "A1"}, USER)

    def test_el_borrado_fisico_del_origen_sigue_prohibido(self):
        self.assertRejected(rk.REFERENCE_DELETE_FORBIDDEN, lambda: catalog_service.delete_record(O, "r-b"))

    def test_desactivar_el_origen_con_campo_activo_es_en_uso_y_no_404(self):
        self.assertRejected(rk.REFERENCE_IN_USE, lambda: catalog_service.deactivate_catalog(O))
        self.assertTrue(self.w.catalogs[O]["activo"])

    def test_sin_columna_sincronizada_se_mantiene_el_rechazo(self):
        self.w.unsynced.add((D, "marca"))

        self.assertRejected(rk.REFERENCE_DESTINATION_PENDING, lambda: self.update("r-b", clave="B2"))
        self.assertEqual(self.keys(), ["A1", "B1"])

    def test_un_destino_sin_fila_de_catalogo_falla_cerrado(self):
        del self.w.catalogs[D]

        with self.assertRaises(Exception) as caught:
            self.update("r-b", clave="B2")

        self.assertEqual((getattr(caught.exception, "status_code", None), self.keys()), (404, ["A1", "B1"]))


class DeactivatedBetweenPlanAndWrite(Base):
    def test_la_referencia_cuenta_aunque_el_destino_se_desactive_despues_del_plan(self):
        plan = rg.involved_plan(catalog_service.get_catalog(O))
        self.deactivate()

        self.assertEqual([item.catalogo_id for item in plan.incoming], [D])
        self.assertReferencedKeyProtected()


class InactiveField(Base):
    def setUp(self):
        super().setUp()
        self.field["activo"] = False

    def test_destino_activo(self):
        self.assertReferencedKeyProtected()
        self.assertWritesAllowed()

    def test_destino_desactivado(self):
        self.deactivate()

        self.assertReferencedKeyProtected()
        self.assertWritesAllowed()

    def test_destino_desactivado_permite_desactivar_el_origen(self):
        self.deactivate()

        catalog_service.deactivate_catalog(O)
        self.assertFalse(self.w.catalogs[O]["activo"])

    def test_destino_desactivado_sin_columna_no_bloquea(self):
        self.deactivate()
        self.w.unsynced.add((D, "marca"))
        self.w.rows(D).clear()                                      # sin columna en la tabla no puede haber valores

        self.update("r-a", clave="Z9")
        self.assertEqual(self.keys(), ["B1", "Z9"])


class RecordDeactivation(StageTwoBase):
    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave", protected=True, conserva_bajas=True, extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.w.reference(D, O, "marca")
        self.w.add(O, "r-a", clave="A1")
        self.w.add(O, "r-b", clave="B1")
        self.w.add(D, "d-1", marca="A1")
        self.w.catalogs[D]["activo"] = False
        patcher = mock.patch.object(rg, "_has_column", lambda catalog, name: name == "_activo" and catalog.get("conserva_bajas") is True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def deactivate_record(self, registro_id):
        script = rg.record_deactivation_script(catalog_service.get_catalog(O), registro_id)
        rg.execute(script, lambda: SimpleNamespace(query_parameters=[rg._p("actualizado_por", USER)], labels={}))

    def test_baja_de_referenciado_es_en_uso_y_de_libre_se_permite(self):
        self.assertRejected(rk.REFERENCE_IN_USE, lambda: self.deactivate_record("r-a"))
        self.deactivate_record("r-b")

        self.assertEqual([row.get("_activo") for row in self.w.rows(O)], [None, False])


class HistoricClose(StageTwoBase):
    def setUp(self):
        super().setUp()
        self.w.catalog(5, historic=True, key="codigo", extra=[("nombre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.w.reference(D, H, "sucursal")

        for entity, code in (("e-1", "S1"), ("e-2", "S2")):
            self.w.add(H, entity, codigo=code, nombre=code, _vigencia_desde=date(2026, 1, 1))
            self.w.reserve(H, code, code)

        self.w.add(D, "d-1", sucursal="S1")
        self.w.catalogs[D]["activo"] = False
        world = self.w

        def versions(ctx, entidad_id):
            return [dict(row, _vigencia_desde=row.get("_vigencia_desde", date(2026, 1, 1))) for row in world.rows(H) if row["_entidad_id"] == entidad_id]

        patcher = mock.patch.object(temporal_service, "read_versions", versions)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cierre_de_referenciada_es_en_uso_y_de_libre_se_permite(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            temporal_service.close(H, "e-1", "2026-06-30", 1, USER)

        self.assertEqual(caught.exception.code, rk.REFERENCE_IN_USE)
        temporal_service.close(H, "e-2", "2026-06-30", 1, USER)

        self.assertEqual([row.get("_vigencia_hasta") is None for row in self.w.rows(H)], [True, False])


if __name__ == "__main__":
    unittest.main()
