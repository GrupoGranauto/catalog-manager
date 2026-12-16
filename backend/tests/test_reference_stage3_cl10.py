"""CAT-LOOKUP etapa 3, CL-10: el conteo sale de la fuente base cuando es equivalente (C1) y la metadata de los origenes se lee por lote (M2). SQLite; NO es BigQuery."""

import threading
import unittest
from unittest import mock

from reference_stage3_world import StageThreeBase, TODAY

from app.services import reference_read
from app.services.catalog_service import catalog_service
from app.utils.cache import metadata_cache

SEARCH = {"search": "acme"}
KEY_FILTER = {"filters": [{"field": "cliente", "value": "a1"}]}
PRESENTATION_FILTER = {"filters": [{"field": "cliente", "by": "presentacion", "value": "bet"}]}
CASES = {"sin condicion": {}, "busqueda": SEARCH, "filtro por llave": KEY_FILTER, "filtro por presentacion": PRESENTATION_FILTER,
         "filtro por llave en lista": {"filters": [{"field": "cliente", "by": "llave", "values": ["B2", "A1"]}]}, "filtro por folio": {"filters": [{"field": "folio", "value": "f1"}]}}


class CountSource(StageThreeBase):
    """C1: cual es la tabla del COUNT, y que el total sea EXACTAMENTE el de contar sobre `__ref`."""

    def setUp(self):
        super().setUp()
        self.clients, self.branches, self.target = self.scenario()
        self.sync(self.target)
        self.base, self.view = self.w.ref(self.target), self.w.ref(self.target, "__ref")

    def count_sources(self, **kwargs):
        metadata_cache.clear()
        self.w.queries.clear()
        catalog_service.list_records_page(self.target, limit=50, **kwargs)

        return [sql for sql, _ in self.w.queries if "COUNT(*) AS total" in sql]

    def test_sin_condicion_o_con_llave_se_cuenta_sobre_la_tabla(self):
        for name in ("sin condicion", "filtro por llave", "filtro por llave en lista", "filtro por folio"):
            with self.subTest(name):
                counts = self.count_sources(**CASES[name])

                self.assertEqual(len(counts), 1)
                self.assertIn(f"FROM `{self.base}`", counts[0])
                self.assertNotIn("__ref", counts[0])

    def test_busqueda_y_presentacion_siguen_sobre_la_vista(self):
        for name in ("busqueda", "filtro por presentacion"):
            with self.subTest(name):
                counts = self.count_sources(**CASES[name])

                self.assertIn(f"FROM `{self.view}`", counts[0])

    def test_el_conteo_no_cambia_con_o_sin_la_optimizacion(self):
        for name, kwargs in CASES.items():
            metadata_cache.clear()
            fast = catalog_service.list_records_page(self.target, limit=50, **kwargs)
            fast_count = catalog_service.count_records(self.target, search=kwargs.get("search"), filters=kwargs.get("filters"))
            metadata_cache.clear()

            with mock.patch.object(catalog_service, "_count_source", lambda catalog, catalog_id, scope, read_ref, condition: (read_ref, None)):
                slow = catalog_service.list_records_page(self.target, limit=50, **kwargs)
                slow_count = catalog_service.count_records(self.target, search=kwargs.get("search"), filters=kwargs.get("filters"))

            with self.subTest(name):
                self.assertEqual((fast["total"], fast["total_unfiltered"], fast_count), (slow["total"], slow["total_unfiltered"], slow_count))
                self.assertEqual([row["registro_id"] for row in fast["data"]], [row["registro_id"] for row in slow["data"]])

    def test_total_es_el_conteo_exacto_de_la_tabla_viva(self):
        self.assertEqual(catalog_service.list_records_page(self.target, limit=50)["total_unfiltered"], 6)
        self.w.add(self.target, "r7", folio="F7", cliente="A1", plaza=10)
        metadata_cache.clear()

        self.assertEqual(catalog_service.list_records_page(self.target, limit=50)["total_unfiltered"], 7)

    def test_vista_desactualizada_sigue_dando_409_aunque_el_conteo_use_la_tabla(self):
        self.w.add_column(self.base, "extra", "STRING")                          # la tabla cambia y la firma de `__ref` ya no coincide
        self.w.fields.append({**self.w.fields[-1], "campo_id": "f-extra", "nombre_campo": "extra", "orden": 99})
        metadata_cache.clear()

        self.assertRejected("REFERENCE_VIEW_OUTDATED", lambda: catalog_service.list_records_page(self.target, limit=50))
        self.assertRejected("REFERENCE_VIEW_OUTDATED", lambda: catalog_service.count_records(self.target))

    def test_sin_referencias_resueltas_no_cambia_nada(self):
        with mock.patch.object(reference_read, "specs", lambda catalog: []):
            self.assertEqual(catalog_service._count_source(catalog_service.get_catalog(self.target), self.target, None, "x.y.z", None), ("x.y.z", None))


class HistoricCountSource(StageThreeBase):
    """C1 en un destino Historico: `actual` cuenta con el MISMO predicado de vigencia que `__actual`; `todos` no filtra."""

    def setUp(self):
        super().setUp()
        _, _, self.target = self.scenario(historic_destination=True)
        self.w.add(self.target, "r7", folio="F7", cliente="A1", plaza=10, _vigencia_hasta=TODAY)         # cerrada hoy: ya no esta en vigor
        self.w.add(self.target, "r8", folio="F8", cliente="B2", plaza=10, _vigencia_desde="2999-01-01")  # futura
        self.sync(self.target)

    def counts(self, vigencia, **kwargs):
        metadata_cache.clear()
        self.w.queries.clear()
        page = catalog_service.list_records_page(self.target, limit=50, vigencia=vigencia, **kwargs)

        return page, [sql for sql, _ in self.w.queries if "COUNT(*) AS total" in sql]

    def test_actual_cuenta_sobre_la_base_con_el_predicado_de_vigencia(self):
        page, counts = self.counts("actual")

        self.assertEqual((page["total_unfiltered"], len(page["data"])), (6, 6))
        self.assertIn(f"FROM `{self.w.ref(self.target)}` WHERE", counts[0])
        self.assertIn("_vigencia_desde", counts[0])
        self.assertNotIn("__actual", counts[0])

    def test_todos_cuenta_sin_predicado(self):
        page, counts = self.counts("todos")

        self.assertEqual(page["total_unfiltered"], 8)
        self.assertNotIn("WHERE", counts[0])

    def test_conteo_equivalente_a_contar_sobre_actual(self):
        for vigencia in ("actual", "todos"):
            for name, kwargs in CASES.items():
                metadata_cache.clear()
                fast = catalog_service.list_records_page(self.target, limit=50, vigencia=vigencia, **kwargs)
                metadata_cache.clear()

                with mock.patch.object(catalog_service, "_count_source", lambda catalog, catalog_id, scope, read_ref, condition: (read_ref, None)):
                    slow = catalog_service.list_records_page(self.target, limit=50, vigencia=vigencia, **kwargs)

                with self.subTest(vigencia=vigencia, caso=name):
                    self.assertEqual((fast["total"], fast["total_unfiltered"]), (slow["total"], slow["total_unfiltered"]))


class BatchMetadata(StageThreeBase):
    """M2: la metadata de los origenes cuesta 3 lecturas por lote (estados, campos, allowlist), no 3 por referencia."""

    def setUp(self):
        super().setUp()
        _, _, self.target = self.scenario()
        self.sync(self.target)

    def cold_specs(self):
        metadata_cache.clear()
        self.w.batch_calls.clear()
        self.w.queries.clear()

        return reference_read.specs(catalog_service.get_catalog(self.target))

    def test_lecturas_por_lote_constantes(self):
        self.assertEqual(len(self.cold_specs()), 2)
        self.assertEqual(sorted(self.w.batch_calls), ["allowlist", "fields", "states"])

        reference_queries = [sql for sql, _ in self.w.queries if "referencia IS NOT NULL" in sql]

        self.assertEqual(len(reference_queries), 1)

    def test_con_mas_referencias_las_lecturas_siguen_siendo_las_mismas(self):
        extra = self.w.catalog(9, [("codigo", "STRING", {"key": True}), ("nombre", "STRING")], retention=True)
        self.w.add(extra, "x1", codigo="Q", nombre="Quinta")

        for number in range(4):
            self.w.reference(self.target, f"otro{number}", extra, shown="nombre")

        self.sync(self.target)

        self.assertEqual(len(self.cold_specs()), 6)
        self.assertEqual(sorted(self.w.batch_calls), ["allowlist", "fields", "states"])

    def test_en_caliente_no_hay_lecturas(self):
        self.cold_specs()
        self.w.batch_calls.clear()
        self.w.queries.clear()
        reference_read.specs(catalog_service.get_catalog(self.target))

        self.assertEqual((self.w.batch_calls, self.w.queries), ([], []))

    def test_un_origen_inexistente_falla_cerrado(self):
        for field in self.w.fields:
            if field["nombre_campo"] == "cliente":
                field["referencia"] = field["referencia"].replace("00000001", "00000099") if "00000001" in field["referencia"] else field["referencia"].replace(self.clients_id(), "no-existe")

        metadata_cache.clear()

        self.assertRejected("REFERENCE_VIEW_OUTDATED", lambda: reference_read.specs(catalog_service.get_catalog(self.target)))

    def clients_id(self):
        return next(catalog_id for catalog_id, row in self.w.catalogs.items() if row["nombre"] and catalog_id != self.target and "1" in catalog_id)

    def test_lecturas_simultaneas_en_frio_comparten_un_solo_vuelo(self):
        metadata_cache.clear()
        self.w.batch_calls.clear()
        catalog = catalog_service.get_catalog(self.target)
        results, errors = [], []
        barrier = threading.Barrier(6)

        def worker():
            try:
                barrier.wait(timeout=5)
                results.append(len(reference_read.specs(catalog)))
            except Exception as error:  # pragma: no cover
                errors.append(error)

        threads = [threading.Thread(target=worker) for _ in range(6)]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join(timeout=10)

        self.assertEqual((errors, results), ([], [2] * 6))
        self.assertEqual(sorted(self.w.batch_calls), ["allowlist", "fields", "states"])          # una sola resolucion para los seis

    def test_una_invalidacion_durante_el_calculo_no_deja_datos_viejos(self):
        catalog = catalog_service.get_catalog(self.target)
        metadata_cache.clear()
        original = self.w.fields_many

        def invalidating(ids):
            metadata_cache.clear()                                                                # llega una mutacion mientras se resuelve

            return original(ids)

        with mock.patch.object(reference_read.reference_key_service, "_fields_many", invalidating):
            self.assertEqual(len(reference_read.specs(catalog)), 2)

        hit, _ = metadata_cache.get(("reference_specs", self.target))

        self.assertFalse(hit)                                                                      # el resultado se sirvio pero NO quedo en la cache

    def test_la_cache_se_invalida_con_cualquier_mutacion_decorada(self):
        self.cold_specs()
        hit, _ = metadata_cache.get(("reference_specs", self.target))

        self.assertTrue(hit)
        metadata_cache.clear()
        hit, _ = metadata_cache.get(("reference_specs", self.target))

        self.assertFalse(hit)


class CacheGeneration(unittest.TestCase):
    def test_set_if_current(self):
        from app.utils.cache import TTLCache

        cache = TTLCache(default_ttl=30)
        generation = cache.generation

        self.assertTrue(cache.set_if_current("a", 1, generation))
        cache.clear()
        self.assertFalse(cache.set_if_current("b", 2, generation))
        self.assertEqual((cache.get("a"), cache.get("b")), ((False, None), (False, None)))
        self.assertTrue(cache.set_if_current("c", 3, cache.generation))


if __name__ == "__main__":
    unittest.main()
