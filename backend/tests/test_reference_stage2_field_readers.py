"""CAT-LOOKUP R15: el alta de un campo REFERENCIA con los LECTORES REALES de catalogo y campos (no se sustituyen). El cliente BigQuery es simulado y devuelve SOLO las columnas que cada
consulta selecciona, como BigQuery. La recursion SQL de ciclos NO se ejecuta aqui: el mundo la interpreta (la ejecucion real queda para DEV)."""

import json
import unittest
from unittest import mock

from tests.reference_stage2_world import OTHER_ORG, StageTwoBase, cid, fid

from app.config import settings
from app.routes import catalogs as catalog_routes
from app.services import reference_keys as rk
from app.services.catalog_service import CalculatedFieldsDisabledError, catalog_service
from app.utils.cache import metadata_cache

O, D, A, B, C = cid(1), cid(2), cid(3), cid(4), cid(5)


class RealReaders(StageTwoBase):
    switch = True
    real_readers = True

    def setUp(self):
        super().setUp()
        self.w.catalog(1, key="k1", extra=[("n1", "STRING")])
        self.w.catalog(2, extra=[("texto", "STRING")])

    @staticmethod
    def contract(origin=1, key=1, shown=2):
        return {"v": 1, "catalogo_id": cid(origin), "campo_llave_id": fid(origin * 100 + key), "campo_presentacion_id": fid(origin * 100 + shown)}

    def create(self, destination, name, contract, tipo=None):
        metadata_cache.clear()
        order = 1 + max([f["orden"] for f in self.w.fields if f["catalogo_id"] == destination] or [0])

        return catalog_service.create_catalog_field(destination, name, name, tipo, False, order, referencia=contract, actor={"usuario_id": "admin"})

    def stored(self, name):
        return [f for f in self.w.fields if f["nombre_campo"] == name]

    def reason(self, name, contract, destination=D, tipo=None):
        error = self.assertRejected(rk.REFERENCE_FIELD_INVALID, lambda: self.create(destination, name, contract, tipo))
        self.assertEqual(self.stored(name), [])

        return error.detail["reason"]


class ValidCreation(RealReaders):
    def test_alta_con_llave_declarada(self):
        result = self.create(D, "marca", self.contract())

        self.assertEqual(result["referencia"], self.contract())
        [created] = self.stored("marca")
        self.assertEqual((created["tipo"], json.loads(created["referencia"])), ("STRING", self.contract()))

    def test_el_tipo_es_el_de_la_llave(self):
        self.w.catalog(3, key="num", key_tipo="INT64", extra=[("n3", "STRING")])

        self.create(D, "numero", self.contract(origin=3), tipo="INT64")

        self.assertEqual(self.stored("numero")[0]["tipo"], "INT64")

    def test_ruta_http_de_alta(self):
        metadata_cache.clear()
        data = {"nombre_campo": "marca", "etiqueta": "Marca", "orden": 9, "referencia": self.contract()}

        with mock.patch.object(catalog_routes, "authorize_catalog") as authorize, mock.patch.object(catalog_routes.audit_service, "event"):
            authorize.return_value.organization_id = self.w.catalogs[D]["organizacion_id"]
            result = catalog_routes.create_catalog_field(D, data, {"usuario_id": "admin"})

        self.assertEqual(result["referencia"]["catalogo_id"], O)
        self.assertEqual(len(self.stored("marca")), 1)


class NegativeControls(RealReaders):
    def test_llave_no_declarada_retirada_inactiva_u_otro_campo(self):
        self.w.catalog(3, key="k3", declared=False, extra=[("n3", "STRING")])        # retirada (reservada)
        self.w.catalog(4, extra=[("a", "STRING"), ("b", "STRING")])                  # nunca declarada
        self.w.catalog(5, key="k5", extra=[("n5", "STRING")])
        self.w.key_field(cid(5))["activo"] = False

        self.assertEqual(self.reason("retirada", self.contract(origin=3)), "key_not_declared")
        self.assertEqual(self.reason("sin_llave", self.contract(origin=4)), "key_not_declared")
        self.assertEqual(self.reason("inactiva", self.contract(origin=5)), "key_not_declared")
        self.assertEqual(self.reason("no_es_llave", self.contract(key=2, shown=1)), "key_not_declared")

    def test_presentacion_invalida(self):
        self.w.catalog(3, key="k3", extra=[("foto", "IMAGEN"), ("viejo", "STRING"), ("calc", "STRING")])
        self.w.fields[-2]["activo"] = False

        self.assertEqual(self.reason("imagen", self.contract(origin=3, shown=2)), "presentation_invalid")
        self.assertEqual(self.reason("baja", self.contract(origin=3, shown=3)), "presentation_invalid")
        self.assertEqual(self.reason("inexistente", self.contract(shown=99)), "presentation_invalid")

    def test_origen_con_calculados(self):
        """Presentacion calculada: rechazada. Con la funcion apagada, un origen con calculados responde 409, como en la lectura general. Solo se fijan las lecturas del DESTINO (el origen se
        lee de verdad); la lectura combinada de la funcion encendida no esta simulada."""

        self.w.catalog(3, key="k3", extra=[("n", "STRING"), ("calc", "STRING")])
        self.w.fields[-1]["calculo"] = {"op": "x"}
        destination = [mock.patch.object(catalog_service, "_has_calculo_column", lambda: True), mock.patch.object(catalog_service, "get_catalog", lambda catalog_id: dict(self.w.catalogs[catalog_id])),
                       mock.patch.object(catalog_service, "get_catalog_fields", lambda catalog_id: [])]

        for patcher in destination:
            patcher.start()
            self.addCleanup(patcher.stop)

        with mock.patch.object(settings, "calculated_fields_enabled", True):
            self.assertEqual(self.reason("calculada", self.contract(origin=3, shown=3)), "presentation_invalid")

        with mock.patch.object(settings, "calculated_fields_enabled", False):
            with self.assertRaises(CalculatedFieldsDisabledError):
                self.create(D, "apagada", self.contract(origin=3, shown=2))

        self.assertEqual(self.stored("apagada"), [])

    def test_origen_ajeno_o_incompatible(self):
        self.w.catalog(3, org=OTHER_ORG, key="k", extra=[("n", "STRING")])
        self.w.catalog(4, key="k", extra=[("n", "STRING")], proyecto_bigquery="otro-proyecto")
        self.w.catalog(5, key="k", extra=[("n", "STRING")], dataset_bigquery="ds_ajeno")

        self.assertEqual(self.reason("otra_org", self.contract(origin=3)), "origin_not_found")
        self.assertEqual(self.reason("inexistente", self.contract(origin=9)), "origin_not_found")
        self.assertEqual(self.reason("proyecto", self.contract(origin=4)), "other_project")
        self.assertEqual(self.reason("dataset", self.contract(origin=5)), "dataset_not_allowed")
        self.assertEqual(self.reason("propio", self.contract(), destination=O), "same_catalog")
        self.assertEqual(self.reason("tipo", self.contract(), tipo="INT64"), "type_mismatch")

    def test_origen_desactivado_o_en_eliminacion(self):
        for name, change in (("baja", {"activo": False}), ("solicitada", {"borrado_solicitado": True}), ("en_curso", {"borrado_estado": "DELETING"})):
            with self.subTest(name):
                original = dict(self.w.catalogs[O])
                self.w.catalogs[O].update(change)

                try:
                    self.assertEqual(self.reason(name, self.contract()), "origin_inactive")
                    self.assertEqual(self.w.scripts + self.w.lock_log, [])
                finally:
                    self.w.catalogs[O] = original

    def test_interruptor_apagado(self):
        with mock.patch.object(settings, "reference_keys_enabled", False):
            self.assertRejected(rk.REFERENCE_KEYS_DISABLED, lambda: self.create(D, "marca", self.contract()))

    def test_llave_retirada_entre_la_comprobacion_y_la_transaccion(self):
        from app.services import reference_guard as rg

        ensure = rg.ensure_reference_controls

        def retire_then_ensure(*args):
            self.w.key_field(O)["clave_referencia"] = False

            return ensure(*args)

        with mock.patch.object(rg, "ensure_reference_controls", retire_then_ensure):
            self.assertRejected(rk.REFERENCE_CONFIG_CHANGED, lambda: self.create(D, "marca", self.contract()))

        self.assertEqual(self.stored("marca"), [])


class Cycles(RealReaders):
    def setUp(self):
        super().setUp()

        for n in (3, 4, 5):
            self.w.catalog(n, key=f"k{n}", extra=[(f"n{n}", "STRING")])

    def test_ciclo_directo(self):
        self.create(A, "hacia_b", self.contract(origin=4))

        self.assertRejected(rk.REFERENCE_CYCLE, lambda: self.create(B, "hacia_a", self.contract(origin=3)))
        self.assertEqual(self.stored("hacia_a"), [])

    def test_ciclo_indirecto(self):
        self.create(A, "hacia_b", self.contract(origin=4))
        self.create(B, "hacia_c", self.contract(origin=5))

        self.assertRejected(rk.REFERENCE_CYCLE, lambda: self.create(C, "hacia_a", self.contract(origin=3)))
        self.assertEqual(self.stored("hacia_a"), [])

    def test_cadena_y_rombo_sin_ciclo_se_aceptan(self):
        self.create(A, "hacia_b", self.contract(origin=4))
        self.create(B, "hacia_c", self.contract(origin=5))
        self.create(A, "hacia_c", self.contract(origin=5))

        self.assertEqual(len(self.stored("hacia_b") + self.stored("hacia_c")), 3)


class GeneralReaders(RealReaders):
    def test_los_lectores_generales_no_nombran_la_columna_de_llave(self):
        """Con el interruptor apagado o la metadata sin migrar, leer campos no puede mencionar `clave_referencia`: R15 se corrige en el alta de referencias, no en el lector general."""

        metadata_cache.clear()
        catalog_service.get_catalog_fields(O)

        sql = " ".join(str(query[0]) for query in self.client.queries)
        self.assertNotIn("clave_referencia", sql)


if __name__ == "__main__":
    unittest.main()
