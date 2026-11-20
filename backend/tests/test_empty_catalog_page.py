"""SPECULATIVE-EMPTY-CATALOG-PAGE: un catalogo vacio no paga la pagina especulativa de PERF-3. BigQuery simulado, sin red.

La pista de «vacio» (conteo de la lectura anterior o `num_rows` de la tabla ya leida) solo decide CUANDO se lanza la pagina; el total y los datos salen siempre del conteo exacto de la
peticion. Por eso toda prueba compara tambien la respuesta, no solo el numero de operaciones.

    python -m unittest discover -s tests -p "test_empty_catalog_page.py" -v
"""

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from test_perf3_serial_reads import CAT, INTERNAL, PHYS, World, catalog_service, metadata_cache, mod, table
from fastapi import HTTPException

KEYS = {"total", "total_unfiltered", "limit", "offset", "data"}


class EmptyCatalogPage(World):
    def run_page(self, **kwargs):
        catalog_service.get_catalog_organization_id(CAT)

        return catalog_service.list_records_page(CAT, **kwargs)

    def pages(self):
        return self.count("query", "page")

    def with_num_rows(self, rows):
        self.tables[PHYS] = SimpleNamespace(**{**vars(table(["registro_id", "A", "B", *INTERNAL])), "num_rows": rows})

    # --- catalogo vacio -------------------------------------------------------------------------------------------------------------------

    def test_vacio_con_num_rows_cero_no_ejecuta_la_pagina_y_la_respuesta_es_la_misma(self):
        self.total = 0
        self.with_num_rows(0)

        result = self.run_page(limit=10)

        self.assertEqual((self.count("query", "count"), self.pages()), (1, 0))
        self.assertEqual(result, {"total": 0, "total_unfiltered": 0, "limit": 10, "offset": 0, "data": []})
        self.assertEqual(set(result), KEYS)

    def test_vacio_en_caliente_la_segunda_lectura_ya_no_lanza_la_pagina(self):
        self.total = 0

        first = self.run_page(limit=10)                       # sin pista todavia: la pagina especulativa de siempre (se descarta)
        self.assertEqual(self.pages(), 1)

        self.ops.clear()
        second = self.run_page(limit=10)

        self.assertEqual(sorted(self.ops), [("query", "count")])
        self.assertEqual(first, second)
        self.assertEqual(second, {"total": 0, "total_unfiltered": 0, "limit": 10, "offset": 0, "data": []})

    # --- catalogo con filas: sin regresion ---------------------------------------------------------------------------------------------

    def test_con_filas_conteo_y_pagina_se_ejecutan_y_siguen_solapados(self):
        self.with_num_rows(25)
        self.slow = 0.15

        started = time.perf_counter()
        result = self.run_page(limit=10)
        elapsed = time.perf_counter() - started

        self.assertEqual((self.count("query", "count"), self.pages()), (1, 1))
        self.assertEqual((result["total"], len(result["data"])), (25, 10))
        self.assertLess(elapsed, 0.15 * 3)

    def test_con_filas_la_segunda_lectura_sigue_lanzando_pagina_y_conteo_a_la_vez(self):
        self.run_page(limit=10)
        self.ops.clear()
        self.slow = 0.15

        started = time.perf_counter()
        self.run_page(limit=10)
        elapsed = time.perf_counter() - started

        self.assertEqual(sorted(self.ops), sorted([("query", "count"), ("query", "page")]))
        self.assertLess(elapsed, 0.15 * 2.5)                   # en serie serian conteo + pagina

    # --- pista equivocada: nunca cambia la respuesta -----------------------------------------------------------------------------------

    def test_pista_de_vacio_equivocada_por_num_rows_devuelve_las_mismas_filas(self):
        self.with_num_rows(0)                                  # metadatos atrasados: la tabla ya tiene filas
        self.total = 25

        result = self.run_page(limit=10)

        self.assertEqual((self.count("query", "count"), self.pages()), (1, 1))      # la pagina va DESPUES del conteo, como antes de PERF-3
        self.assertEqual((result["total"], result["total_unfiltered"], len(result["data"])), (25, 25, 10))
        self.assertEqual(self.ops.index(("query", "count")) < self.ops.index(("query", "page")), True)

    def test_pista_recordada_equivocada_se_corrige_sola_y_devuelve_las_filas(self):
        self.total = 0
        self.run_page(limit=10)                                # recuerda «vacio»

        self.total = 25                                        # alguien inserto filas despues
        self.ops.clear()
        result = self.run_page(limit=10)

        self.assertEqual((self.count("query", "count"), self.pages()), (1, 1))
        self.assertEqual((result["total"], len(result["data"])), (25, 10))

        self.ops.clear()
        self.run_page(limit=10)                                # la pista se actualizo: vuelve el solape

        self.assertEqual(sorted(self.ops), sorted([("query", "count"), ("query", "page")]))

    def test_pista_de_hay_filas_equivocada_solo_paga_la_pagina_de_siempre(self):
        self.total = 25
        self.run_page(limit=10)
        self.total = 0                                         # la tabla se vacio
        self.ops.clear()

        result = self.run_page(limit=10)

        self.assertEqual((self.count("query", "count"), self.pages()), (1, 1))
        self.assertEqual((result["total"], result["data"]), (0, []))                # el conteo manda: la pagina especulativa se descarta

    # --- filtros y offset: contrato intacto ---------------------------------------------------------------------------------------------

    def test_filtro_sin_coincidencias_y_con_coincidencias_no_usan_la_pista(self):
        self.total = 0
        self.run_page(limit=10)                                # pista «vacio»
        self.ops.clear()
        self.total = 30

        result = self.run_page(limit=10, search="zzz")

        self.assertEqual((self.count("query", "count"), self.pages()), (1, 1))
        self.assertEqual((result["total"], len(result["data"])), (30, 10))

    def test_filtro_con_cero_coincidencias_no_pide_pagina(self):
        self.total = 0

        result = self.run_page(limit=10, search="zzz")

        self.assertEqual(self.pages(), 0)
        self.assertEqual(result["data"], [])

    def test_offset_mayor_que_cero_conserva_su_camino_con_y_sin_pista(self):
        self.total = 0
        self.run_page(limit=10)                                # pista «vacio»
        self.total = 30
        self.ops.clear()

        inside = self.run_page(limit=10, offset=20)
        beyond = self.run_page(limit=10, offset=100)

        self.assertEqual(len(inside["data"]), 10)
        self.assertEqual(beyond["data"], [])
        self.assertEqual(self.pages(), 1)                      # solo la pagina dentro de rango; la de fuera de rango no consulta

    def test_pagina_fuera_de_rango_no_se_confunde_con_catalogo_vacio(self):
        self.total = 30
        self.run_page(limit=10)

        beyond = self.run_page(limit=10, offset=100)

        self.assertEqual((beyond["total"], beyond["total_unfiltered"], beyond["data"]), (30, 30, []))
        self.assertEqual(metadata_cache.get(("records_empty_hint", CAT)), (True, False))

    # --- errores: nunca se convierten en records=[] -------------------------------------------------------------------------------------

    def test_error_del_conteo_con_pista_de_vacio_se_propaga(self):
        self.total = 0
        self.run_page(limit=10)
        self.count_error = HTTPException(status_code=422, detail="presupuesto")

        with self.assertRaises(HTTPException) as caught:
            self.run_page(limit=10)

        self.assertEqual(caught.exception.status_code, 422)

    def test_tabla_inexistente_sigue_siendo_404_con_pista_de_vacio(self):
        self.total = 0
        self.run_page(limit=10)
        self.tables.clear()
        metadata_cache.clear()

        with self.assertRaises(HTTPException) as caught:
            self.run_page(limit=10)

        self.assertEqual(caught.exception.status_code, 404)

    def test_un_error_de_la_pagina_posterior_al_conteo_no_se_oculta(self):
        self.total = 0
        self.run_page(limit=10)                                # pista «vacio»
        self.total = 25

        with mock.patch.object(mod.CatalogService, "_page_rows", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.run_page(limit=10)

    # --- sin trabajo vivo ---------------------------------------------------------------------------------------------------------------

    def test_ninguna_lectura_sobrevive_a_la_peticion(self):
        self.total = 25
        self.slow = 0.05

        self.run_page(limit=10)

        self.assertTrue(self.page_done.is_set())

    def test_la_pista_la_borra_el_vaciado_de_metadatos(self):
        self.total = 0
        self.run_page(limit=10)

        metadata_cache.clear()
        self.ops.clear()
        self.run_page(limit=10)

        self.assertEqual(self.pages(), 1)                      # sin pista: la lectura especulativa de siempre


if __name__ == "__main__":
    unittest.main()
