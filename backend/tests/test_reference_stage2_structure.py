"""CAT-LOOKUP etapa 2: estructura bajo controles (CL-03, CL-06, CL-13, CL-18 simulados). Campos del origen, estado del catalogo, campos REFERENCIA y ciclos. Sin red; datos sinteticos."""

import unittest
from unittest import mock

from reference_stage2_world import OTHER_ORG, StageTwoBase, cid, fid

from app.config import settings
from app.services import reference_control as rc
from app.services import reference_keys as rk
from app.services.catalog_service import catalog_service

O, D = cid(1), cid(2)


class StructureBase(StageTwoBase):
    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="clave", extra=[("nombre", "STRING"), ("libre", "STRING")])
        self.w.catalog(2, extra=[("descripcion", "STRING")])
        self.ref = self.w.reference(D, O, "marca", presentation=fid(102))                     # presentacion = `nombre`
        for patcher in (
            mock.patch.object(catalog_service, "_sync_view_after_normal_field_change", lambda *a, **k: None),
            mock.patch.object(catalog_service, "_assert_type_change_allowed", lambda *a, **k: None),
            mock.patch.object(catalog_service, "_control_version", lambda *a, **k: 1),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def field(self, campo_id):
        return next(f for f in self.w.fields if f["campo_id"] == campo_id)


class OriginFields(StructureBase):
    def test_desactivar_la_presentacion_usada_es_409(self):
        self.assertRejected(rk.REFERENCE_IN_USE, lambda: catalog_service.deactivate_catalog_field(O, fid(102)))
        self.assertTrue(self.field(fid(102))["activo"])

    def test_desactivar_un_campo_libre_va_bajo_el_control_del_origen(self):
        catalog_service.deactivate_catalog_field(O, fid(103))

        self.assertFalse(self.field(fid(103))["activo"])
        self.assertEqual(self.w.lock_log, [rc.control_for(rc.SCOPE_CATALOG, O).name])

    def test_la_llave_no_se_desactiva(self):
        self.assertRejected(rk.REFERENCE_KEY_RESERVED, lambda: catalog_service.deactivate_catalog_field(O, fid(101)))

    def test_cambio_de_tipo_de_la_presentacion_usada_es_409(self):
        self.assertRejected(rk.REFERENCE_IN_USE, lambda: catalog_service.update_catalog_field(O, fid(102), "nombre", "INT64", False, 2))
        self.assertEqual(self.field(fid(102))["tipo"], "STRING")

    def test_referencia_creada_entre_la_lectura_y_la_baja_se_detecta(self):
        """La guarda leyo la configuracion; antes de la transaccion otro catalogo empieza a usar `libre`: la huella cambia -> 409, nada escrito."""

        from app.services import reference_guard as rg

        real = rg.field_change_guard

        def then_reference(*args, **kwargs):
            steps = real(*args, **kwargs)
            self.w.catalog(3)
            self.w.reference(cid(3), O, "otra", presentation=fid(103))

            return steps

        with mock.patch.object(rg, "field_change_guard", then_reference):
            self.assertRejected(rk.REFERENCE_CONFIG_CHANGED, lambda: catalog_service.deactivate_catalog_field(O, fid(103)))

        self.assertTrue(self.field(fid(103))["activo"])


class DestinationFields(StructureBase):
    def test_el_tipo_de_un_campo_referencia_es_inmutable(self):
        self.assertRejected(rk.REFERENCE_FIELD_IMMUTABLE, lambda: catalog_service.update_catalog_field(D, self.ref["campo_id"], "marca", "INT64", False, self.ref["orden"]))


class CatalogState(StructureBase):
    def test_desactivar_un_origen_con_referencias_activas_es_409(self):
        self.assertRejected(rk.REFERENCE_IN_USE, lambda: catalog_service.deactivate_catalog(O))
        self.assertTrue(self.w.catalogs[O]["activo"])
        self.assertEqual(self.w.lock_log[0], rc.control_for(rc.SCOPE_ORGANIZATION, self.w.catalogs[O]["organizacion_id"]).name)   # organizacion primero

    def test_desactivar_el_destino_esta_permitido(self):
        catalog_service.deactivate_catalog(D)
        self.assertFalse(self.w.catalogs[D]["activo"])

    def test_origen_con_referencias_inactivas_se_desactiva_pero_no_se_elimina(self):
        self.ref["activo"] = False

        catalog_service.deactivate_catalog(O)
        self.assertFalse(self.w.catalogs[O]["activo"])

        self.w.catalogs[O]["borrado_solicitado"] = True
        from app.services import reference_guard as rg

        script = rg.catalog_state_guard(self.w.catalogs[O], "UPDATE x SET borrado_estado = @state", organization_id=self.w.catalogs[O]["organizacion_id"], all_incoming=True)

        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            rg.run_catalog_state(script, [rg._p("state", "DELETING"), rg._p("catalog_id", O)], self.w.catalogs[O]["organizacion_id"])

        self.assertEqual(caught.exception.code, rk.REFERENCE_IN_USE)                        # P5: referencias entrantes de cualquier estado
        self.assertIsNone(self.w.catalogs[O]["borrado_estado"])


class ReferenceFields(StructureBase):
    switch = True

    def contract(self, origin=O, key=fid(101), shown=fid(102)):
        return {"v": 1, "catalogo_id": origin, "campo_llave_id": key, "campo_presentacion_id": shown}

    def create(self, catalog_id, name, contract, tipo=None, orden=50):
        return catalog_service.create_catalog_field(catalog_id, name, name, tipo, False, orden, referencia=contract, actor={"usuario_id": "admin"})

    def test_interruptor_apagado_rechaza_el_contrato(self):
        with mock.patch.object(settings, "reference_keys_enabled", False):
            self.assertRejected(rk.REFERENCE_KEYS_DISABLED, lambda: self.create(D, "marca2", self.contract()))

    def test_alta_valida_toma_organizacion_y_catalogos_en_orden(self):
        self.w.catalog(3, extra=[("x", "STRING")])

        result = self.create(cid(3), "marca3", self.contract())

        created = self.field(result["campo_id"])
        self.assertEqual((created["tipo"], rk.validate_contract(created["referencia"])["catalogo_id"]), ("STRING", O))
        org = rc.control_for(rc.SCOPE_ORGANIZATION, self.w.catalogs[O]["organizacion_id"]).name
        self.assertEqual(self.w.lock_log, [org, rc.control_for(rc.SCOPE_CATALOG, O).name, rc.control_for(rc.SCOPE_CATALOG, cid(3)).name])

    def test_contratos_invalidos(self):
        self.w.catalog(4, org=OTHER_ORG, key="k", extra=[("n", "STRING")])
        self.w.catalog(6, key="k6", extra=[("n6", "STRING")], proyecto_bigquery="otro-proyecto")
        self.w.catalog(7, key="k7", declared=False, extra=[("n7", "STRING")])
        self.w.catalog(8, key="k8", extra=[("n8", "STRING")], dataset_bigquery="ds_ajeno")
        cases = {
            "dataset_not_allowed": (D, self.contract(origin=cid(8), key=fid(801), shown=fid(802))),
            "same_catalog": (O, self.contract()),
            "origin_not_found": (D, self.contract(origin=cid(4), key=fid(401), shown=fid(402))),
            "other_project": (D, self.contract(origin=cid(6), key=fid(601), shown=fid(602))),
            "key_not_declared": (D, self.contract(origin=cid(7), key=fid(701), shown=fid(702))),
            "presentation_invalid": (D, self.contract(shown=fid(999))),
        }

        for reason, (destination, contract) in cases.items():
            with self.subTest(reason):
                error = self.assertRejected(rk.REFERENCE_FIELD_INVALID, lambda: self.create(destination, f"f_{reason}", contract))
                self.assertEqual(error.detail["reason"], reason)

        self.assertRejected(rk.REFERENCE_FIELD_INVALID, lambda: self.create(D, "tipo_malo", self.contract(), tipo="INT64"))
        self.assertRejected(rk.REFERENCE_CONTRACT_INVALID, lambda: self.create(D, "malo", {"catalogo_id": "nombre"}))

    def test_un_ciclo_se_rechaza(self):
        """D -> O existe. O -> D cerraria el ciclo."""

        self.w.fields.append(self.w._field(D, fid(299), "clave_d", "STRING", 9, clave=True))

        self.assertRejected(rk.REFERENCE_CYCLE, lambda: self.create(O, "vuelta", self.contract(origin=D, key=fid(299), shown=fid(201))))
        self.assertFalse(any(f["nombre_campo"] == "vuelta" for f in self.w.fields))

    def test_configuraciones_concurrentes_que_cerrarian_un_ciclo(self):
        """CL-18 (simulado): X crea C3 -> C4 y, mientras tiene el control de la organizacion, Y intenta C4 -> C3: Y aborta y agota reintentos (409), X confirma.
        Despues Y repetido, ya serializado, ve la arista de X y se rechaza como ciclo."""

        self.w.catalog(3, key="k3", extra=[("n3", "STRING")])
        self.w.catalog(4, key="k4", extra=[("n4", "STRING")])
        outcome = {}

        def concurrent():
            try:
                self.create(cid(4), "a3", self.contract(origin=cid(3), key=fid(301), shown=fid(302)))
            except Exception as error:                                                       # noqa: BLE001
                outcome["y"] = error

        self.w.during_write = concurrent
        self.create(cid(3), "a4", self.contract(origin=cid(4), key=fid(401), shown=fid(402)))

        self.assertEqual(outcome["y"].detail["code"], rk.CATALOG_BUSY)
        self.assertRejected(rk.REFERENCE_CYCLE, lambda: self.create(cid(4), "a3", self.contract(origin=cid(3), key=fid(301), shown=fid(302))))
        self.assertEqual(sum(1 for f in self.w.fields if f["nombre_campo"] in ("a3", "a4")), 1)

    def test_control_del_origen_ausente_falla_cerrado(self):
        self.w.controls.discard(rc.control_for(rc.SCOPE_CATALOG, O).name)
        self.w.catalog(3)

        self.assertRejected(rk.REFERENCE_CONTROL_MISSING, lambda: self.create(cid(3), "m", self.contract()))

    def test_no_reutiliza_una_columna_heredada(self):
        self.w.catalog(3)

        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: object()), mock.patch.object(catalog_service, "_physical_types", lambda table: {"VIEJA": "STRING"}),                 mock.patch.object(catalog_service, "_assert_no_type_clash", lambda *a, **k: None):
            error = self.assertRejected(rk.REFERENCE_FIELD_INVALID, lambda: self.create(cid(3), "vieja", self.contract()))

        self.assertEqual(error.detail["reason"], "column_exists")
        self.assertFalse(any(f["nombre_campo"] == "vieja" for f in self.w.fields))

    def test_el_lote_no_acepta_referencia(self):
        from app.services import field_structure

        with self.assertRaises(field_structure.FieldStructureRejection):
            catalog_service.create_catalog_fields_batch(D, [{"client_id": "a", "nombre_campo": "x", "etiqueta": "x", "tipo": "STRING", "orden": 60, "referencia": self.contract()}])


if __name__ == "__main__":
    unittest.main()
