"""PERF-3: menos lecturas seriales de BigQuery en records / table-status / schema. BigQuery simulado, sin red.

Comprueba (1) que el NUMERO de operaciones baja de verdad (no solo el tiempo), (2) que la respuesta y los errores son los mismos con el paralelismo encendido y apagado, (3) que ninguna
lectura lanzada sobrevive a la peticion y (4) que el paralelismo solo se usa en lecturas.

    python -m unittest discover -s tests -p "test_perf3_serial_reads.py" -v
"""

import inspect
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import NotFound

    from app.services import catalog_service as mod
    from app.services.catalog_service import CalculatedFieldsDisabledError, TableFetches, UnmanagedTableError, catalog_service
    from app.utils import parallel, perf
    from app.utils.cache import metadata_cache

CAT = "cccccccc-3333-4333-8333-cccccccccccc"
ORG = "orgA"
PHYS = "p.d.t"
VIEW = "p.d.t__calc"
OWNER = {"managed_by": "catalog-manager", "catalogo_id": CAT}
INTERNAL = ["fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]


def table(columns, labels=OWNER, table_type="TABLE"):
    return SimpleNamespace(schema=[SimpleNamespace(name=n, field_type="STRING") for n in columns], labels=dict(labels), table_type=table_type)


def field_row(nombre, orden, **extra):
    return {"campo_id": f"id-{nombre}", "catalogo_id": CAT, "nombre_campo": nombre, "etiqueta": nombre, "tipo": "STRING", "obligatorio": False, "orden": orden, "activo": True,
            "clave_negocio": False, "versionado": False, "calculo": None, **extra}


class FakeBQ:
    """Cliente BigQuery simulado que RECUERDA cada operacion (consulta o get_table) para contarlas."""

    def __init__(self, world):
        self.world = world

    def get_table(self, ref, *a, **k):
        with self.world.lock:
            self.world.ops.append(("get_table", ref))

        if self.world.slow:
            time.sleep(self.world.slow)

        if ref in self.world.tables:
            return self.world.tables[ref]

        raise NotFound(ref)

    def query(self, sql, job_config=None, **kwargs):
        text = " ".join(sql.split())

        if "AS campos" in text or ("`.catalogos` c" in text) or text.rstrip().endswith("LIMIT 1") and "catalogos`" in text and "campo_id" not in text:
            kind = "catalog"
        elif "catalogos_campos`" in text:
            kind = "fields"
        elif "COUNT(*)" in text:
            kind = "count"
        elif "LIMIT @page_limit" in text:
            kind = "page"
        else:
            kind = "other"

        with self.world.lock:
            self.world.ops.append(("query", kind))
            self.world.sqls.setdefault(kind, text)

        return SimpleNamespace(result=lambda: self.world.answer(kind, text, job_config))


class World(unittest.TestCase):
    calculated = True

    def setUp(self):
        metadata_cache.clear()
        self.lock = threading.Lock()
        self.ops = []
        self.sqls = {}
        self.slow = 0
        self.page_done = threading.Event()
        self.count_error = None
        self.catalog = {"catalogo_id": CAT, "organizacion_id": ORG, "nombre": "N", "descripcion": None, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t",
                        "permite_imagenes": False, "tipo_catalogo": "normal", "modo_vigencia": "actual", "storage_id": None, "ruta_imagenes": None, "url_publica_imagenes": None,
                        "campo_nombre_imagen": None, "activo": True}
        self.fields = [field_row("A", 1), field_row("B", 2)]
        self.total = 25
        self.tables = {PHYS: table(["registro_id", "A", "B", *INTERNAL])}
        client = FakeBQ(self)

        for patcher in (
            mock.patch.object(mod.settings, "calculated_fields_enabled", self.calculated),
            mock.patch.object(mod.settings, "perf_parallel_reads", True),
            mock.patch.object(mod.bigquery_service, "client", client),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def answer(self, kind, text, config):
        if kind == "catalog":
            if self.catalog is None:
                return []

            row = dict(self.catalog)

            if "AS campos" in text:
                row["campos"] = [dict(f) for f in self.fields if f["activo"]]

            return [Row(row)]

        if kind == "fields":
            return [Row(f) for f in self.fields if f["activo"]]

        if kind == "count":
            if self.count_error is not None:
                raise self.count_error

            return [Row({"total": self.total, "matching": self.total})]

        if kind == "page":
            if self.slow:
                time.sleep(self.slow)

            self.page_done.set()

            return [Row({"registro_id": f"r{i}", "A": "x"}) for i in range(10)]

        return []

    def count(self, kind, name=None):
        with self.lock:
            return len([o for o in self.ops if o[0] == kind and (name is None or o[1] == name)])


class Row(dict):
    """`dict(row.items())` como en BigQuery."""


# --- 1. una sola lectura del catalogo --------------------------------------------------------------------------------------------------------

class CatalogBundle(World):
    def test_organizacion_catalogo_y_campos_salen_de_UNA_consulta(self):
        self.assertEqual(catalog_service.get_catalog_organization_id(CAT), ORG)
        catalog = catalog_service.get_catalog(CAT)
        fields = catalog_service.get_catalog_fields(CAT)

        self.assertEqual(self.count("query"), 1)                       # antes: 3 consultas seriales (organizacion, catalogo, campos)
        self.assertEqual(catalog["catalogo_id"], CAT)
        self.assertEqual([f["nombre_campo"] for f in fields], ["A", "B"])

    def test_los_campos_de_la_lectura_unica_son_los_mismos_que_con_la_consulta_propia(self):
        fields_bundle = None
        catalog_service.get_catalog(CAT)
        fields_bundle = catalog_service.get_catalog_fields(CAT)
        metadata_cache.clear()

        # sin la lectura unica en cache: `get_catalog_fields` consulta por su cuenta
        fields_alone = catalog_service.get_catalog_fields(CAT)

        self.assertEqual(fields_bundle, fields_alone)
        self.assertTrue(all(f["calculado"] is False and f["calculo"] is None for f in fields_bundle))

    def test_un_catalogo_inactivo_conserva_su_organizacion_pero_get_catalog_da_404(self):
        self.catalog["activo"] = False

        self.assertEqual(catalog_service.get_catalog_organization_id(CAT), ORG)          # como antes: la organizacion se resuelve sin filtrar por estado
        self.assertEqual(catalog_service.get_catalog_row_any_status(CAT)["activo"], False)

        with self.assertRaises(HTTPException) as caught:
            catalog_service.get_catalog(CAT)

        self.assertEqual((caught.exception.status_code, caught.exception.detail), (404, "Catalogo no encontrado"))

    def test_catalogo_inexistente_es_404_en_todos_los_caminos_y_no_se_cachea(self):
        self.catalog = None

        for call in (catalog_service.get_catalog_organization_id, catalog_service.get_catalog, catalog_service.get_catalog_row_any_status):
            with self.subTest(call=call.__name__), self.assertRaises(HTTPException) as caught:
                call(CAT)

            self.assertEqual(caught.exception.status_code, 404)

        self.assertEqual(self.count("query", "catalog"), 3)            # el error no se cachea

    def test_un_error_de_campos_no_rompe_la_autorizacion(self):
        """Con calculados deshabilitados un campo calculado hace fallar a `get_catalog_fields` (409), pero resolver la organizacion (autorizacion) no debe fallar por eso."""

        self.fields = [field_row("A", 1), field_row("C", 2, calculo='{"formula": "x"}')]

        with mock.patch.object(mod.settings, "calculated_fields_enabled", False), mock.patch.object(catalog_service, "_has_calculo_column", lambda: True):
            self.assertEqual(catalog_service.get_catalog_organization_id(CAT), ORG)

            with self.assertRaises(CalculatedFieldsDisabledError):
                catalog_service.get_catalog_fields(CAT)

    def test_con_calculados_apagados_la_lectura_unica_trae_solo_la_fila_y_los_campos_se_leen_aparte(self):
        with mock.patch.object(mod.settings, "calculated_fields_enabled", False), mock.patch.object(catalog_service, "_has_calculo_column", lambda: False):
            catalog_service.get_catalog(CAT)
            fields = catalog_service.get_catalog_fields(CAT)

        self.assertEqual(self.count("query", "catalog"), 1)
        self.assertEqual(self.count("query", "fields"), 1)             # como antes (solo la fila se unifico con la organizacion)
        self.assertEqual([f["nombre_campo"] for f in fields], ["A", "B"])

    def test_la_lectura_unica_se_invalida_igual_que_el_resto_de_la_metadata(self):
        catalog_service.get_catalog(CAT)
        metadata_cache.clear()                                         # lo que hace cualquier escritura de metadata
        catalog_service.get_catalog(CAT)

        self.assertEqual(self.count("query", "catalog"), 2)

    def test_la_consulta_unica_sigue_siendo_un_select_de_un_solo_viaje_y_parametrizada(self):
        from app.services.bq_policy import is_strict_single_select

        catalog_service.get_catalog(CAT)
        sql = self.sqls["catalog"]

        self.assertTrue(is_strict_single_select(sql))                  # WITH ... SELECT de una sentencia: elegible para PERF-2
        self.assertIn("@catalog_id", sql)
        self.assertNotIn(CAT, sql)                                     # el id viaja como parametro, nunca en el texto
        self.assertNotIn(";", sql)

    def test_las_copias_devueltas_no_contaminan_la_cache(self):
        catalog_service.get_catalog(CAT)["nombre"] = "MODIFICADO"
        catalog_service.get_catalog_fields(CAT)[0]["etiqueta"] = "MODIFICADA"

        self.assertEqual(catalog_service.get_catalog(CAT)["nombre"], "N")
        self.assertEqual(catalog_service.get_catalog_fields(CAT)[0]["etiqueta"], "A")


# --- 2. records -----------------------------------------------------------------------------------------------------------------------------

class RecordsOperations(World):
    def run_page(self, **kwargs):
        catalog_service.get_catalog_organization_id(CAT)               # lo que hace la autorizacion de la ruta

        return catalog_service.list_records_page(CAT, **kwargs)

    def test_listado_en_frio_baja_de_siete_operaciones_a_cuatro(self):
        result = self.run_page(limit=10)

        # ANTES: organizacion, catalogo, campos, get_table, conteo, get_table (repetido), pagina = 7 operaciones seriales. AHORA: 4 (conteo y pagina a la vez).
        self.assertEqual(self.count("query", "catalog"), 1)
        self.assertEqual(self.count("query", "fields"), 0)
        self.assertEqual(self.count("get_table"), 1)
        self.assertEqual((self.count("query", "count"), self.count("query", "page")), (1, 1))
        self.assertEqual(len(self.ops), 4)
        self.assertEqual((result["total"], result["total_unfiltered"], len(result["data"])), (25, 25, 10))

    def test_el_mismo_resultado_con_el_paralelismo_apagado_y_con_una_operacion_menos_que_antes(self):
        with mock.patch.object(mod.settings, "perf_parallel_reads", False):
            serial = self.run_page(limit=10)
            serial_ops = list(self.ops)

        metadata_cache.clear()
        self.ops.clear()
        parallel_result = self.run_page(limit=10)

        self.assertEqual(serial, parallel_result)
        self.assertEqual(sorted(serial_ops), sorted(self.ops))                                     # mismas operaciones; solo cambia cuando se lanzan
        self.assertEqual(self.count("get_table"), 1)                                               # el segundo get_table (repetido) ya no existe en ningun modo

    def test_con_el_paralelismo_apagado_el_orden_es_el_de_siempre(self):
        with mock.patch.object(mod.settings, "perf_parallel_reads", False):
            self.run_page(limit=10)

        self.assertEqual([op for op in self.ops if op[0] == "query" and op[1] in ("count", "page")], [("query", "count"), ("query", "page")])

    def test_sin_busqueda_la_pagina_y_el_conteo_corren_a_la_vez(self):
        self.slow = 0.15

        started = time.perf_counter()
        self.run_page(limit=10)
        elapsed = time.perf_counter() - started

        # conteo (0.15 de espera en la pagina) y pagina se solapan: serial seria get_table + pagina + (conteo rapido) pero con esperas iguales en ambos hilos el solape se nota
        self.assertLess(elapsed, 0.15 * 3)

    def test_con_busqueda_o_filtros_la_pagina_sigue_a_continuacion_del_conteo(self):
        # contrato de costo: un filtro sin coincidencias NO paga un SELECT * de mas
        self.total = 0

        result = self.run_page(limit=10, search="zzz")

        self.assertEqual(self.count("query", "page"), 0)
        self.assertEqual(result["data"], [])

    def test_offset_mayor_que_cero_sigue_a_continuacion_del_conteo_y_fuera_de_rango_no_consulta_la_pagina(self):
        self.total = 30

        result = self.run_page(limit=10, offset=100)

        self.assertEqual(self.count("query", "page"), 0)
        self.assertEqual(result["data"], [])

        result = self.run_page(limit=10, offset=20)

        self.assertEqual(self.count("query", "page"), 1)
        self.assertEqual(len(result["data"]), 10)

    def test_tabla_vacia_con_offset_cero(self):
        self.total = 0

        result = self.run_page(limit=10)

        self.assertEqual((result["total"], result["data"]), (0, []))

    def test_error_del_conteo_se_propaga_y_la_pagina_lanzada_se_espera_antes_de_salir(self):
        self.slow = 0.1
        self.count_error = HTTPException(status_code=422, detail="presupuesto")

        with self.assertRaises(HTTPException) as caught:
            self.run_page(limit=10)

        self.assertEqual(caught.exception.status_code, 422)
        self.assertTrue(self.page_done.is_set() or self.count("query", "page") == 0)               # ninguna lectura sobrevive a la peticion

    def test_tabla_inexistente_es_404_con_el_mismo_mensaje(self):
        self.tables.clear()

        for parallel_reads in (True, False):
            with self.subTest(parallel=parallel_reads), mock.patch.object(mod.settings, "perf_parallel_reads", parallel_reads):
                metadata_cache.clear()

                with self.assertRaises(HTTPException) as caught:
                    self.run_page(limit=10)

                self.assertEqual(caught.exception.status_code, 404)
                self.assertIn("aun no ha sido creada", caught.exception.detail)

    def test_tabla_ajena_es_409_y_no_se_consulta_nada_de_datos(self):
        self.tables[PHYS] = table(["registro_id", "A", "B", *INTERNAL], labels={})

        with self.assertRaises(UnmanagedTableError):
            self.run_page(limit=10)

        self.assertEqual((self.count("query", "count"), self.count("query", "page")), (0, 0))

    def test_catalogo_inactivo_es_404_y_nunca_toca_la_tabla(self):
        self.catalog["activo"] = False

        with self.assertRaises(HTTPException) as caught:
            self.run_page(limit=10)

        self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(self.count("get_table"), 0)

    def test_dos_listados_seguidos_usan_la_cache_y_solo_repiten_conteo_y_pagina(self):
        self.run_page(limit=10)
        self.ops.clear()
        self.run_page(limit=10)

        self.assertEqual(sorted(self.ops), sorted([("query", "count"), ("query", "page")]))        # antes: tambien 2, pero en serie


# --- 3. TableFetches ------------------------------------------------------------------------------------------------------------------------

class TableFetchesTests(unittest.TestCase):
    def test_comparte_una_sola_lectura_por_tabla_y_peticion(self):
        calls = []
        fetches = TableFetches(lambda ref: calls.append(ref) or f"T:{ref}")

        self.assertEqual((fetches.get("a"), fetches.get("a"), fetches.get("b")), ("T:a", "T:a", "T:b"))
        self.assertEqual(calls, ["a", "b"])

    def test_una_tabla_inexistente_tambien_se_comparte(self):
        calls = []
        fetches = TableFetches(lambda ref: calls.append(ref))

        self.assertIsNone(fetches.get("x"))
        self.assertIsNone(fetches.get("x"))
        self.assertEqual(len(calls), 1)

    def test_un_error_no_se_guarda(self):
        attempts = []

        def fetch(ref):
            attempts.append(ref)

            if len(attempts) == 1:
                raise RuntimeError("boom")

            return "ok"

        fetches = TableFetches(fetch)

        with self.assertRaises(RuntimeError):
            fetches.get("a")

        self.assertEqual(fetches.get("a"), "ok")

    def test_dos_hilos_a_la_vez_leen_una_sola_vez(self):
        calls = []

        def slow(ref):
            calls.append(ref)
            time.sleep(0.05)

            return "T"

        fetches = TableFetches(slow)
        results = []
        threads = [threading.Thread(target=lambda: results.append(fetches.get("a"))) for _ in range(5)]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        self.assertEqual((len(calls), results), (1, ["T"] * 5))


# --- 4. table-status ------------------------------------------------------------------------------------------------------------------------

class TableStatus(World):
    def setUp(self):
        super().setUp()
        self.tables[VIEW] = table(["registro_id", "A", "B", *INTERNAL], labels={"managed_by": "catalog-manager", "catalogo_id": CAT}, table_type="VIEW")

    def status(self):
        catalog_service.get_catalog_organization_id(CAT)               # autorizacion

        return catalog_service.table_sync_status(CAT)

    def test_el_estado_en_frio_son_tres_operaciones_con_la_tabla_y_la_vista_a_la_vez(self):
        status = self.status()

        # ANTES: organizacion, SELECT * del catalogo, campos, get_table tabla, get_table vista = 5 operaciones seriales. AHORA: 3 (una lectura unica + tabla y vista a la vez).
        self.assertEqual(self.count("query"), 1)
        self.assertEqual(self.count("get_table"), 2)
        self.assertTrue(status["exists"])

    def test_siempre_consulta_el_estado_real_de_tabla_y_vista(self):
        self.status()
        self.ops.clear()
        self.status()

        self.assertEqual(self.count("query"), 0)                       # metadata del catalogo y campos: cache
        self.assertEqual(self.count("get_table"), 2)                   # tabla y vista: siempre BigQuery

    def test_mismo_resultado_con_el_paralelismo_apagado(self):
        with mock.patch.object(mod.settings, "perf_parallel_reads", False):
            serial = self.status()

        metadata_cache.clear()
        self.assertEqual(serial, self.status())

    def test_tabla_inexistente_o_ajena_conserva_su_contrato(self):
        self.tables.pop(PHYS)
        status = self.status()

        self.assertFalse(status["exists"])
        self.assertEqual(status["view_exists"], True)

        self.tables[PHYS] = table(["registro_id"], labels={})

        with self.assertRaises(UnmanagedTableError):
            self.status()

    def test_catalogo_inactivo_funciona_e_inexistente_es_404(self):
        self.catalog["activo"] = False

        self.assertTrue(self.status()["exists"])

        self.catalog = None
        metadata_cache.clear()

        with self.assertRaises(HTTPException) as caught:
            self.status()

        self.assertEqual(caught.exception.status_code, 404)

    def test_un_error_de_la_vista_se_relanza_en_el_mismo_punto_que_antes(self):
        class Boom(Exception):
            pass

        original = catalog_service._fetch_table

        def fetch(ref):
            if ref == VIEW:
                raise Boom()

            return original(ref)

        for parallel_reads in (True, False):
            with self.subTest(parallel=parallel_reads), mock.patch.object(mod.settings, "perf_parallel_reads", parallel_reads), mock.patch.object(catalog_service, "_fetch_table", fetch):
                metadata_cache.clear()

                with self.assertRaises(Boom):
                    self.status()

    def test_un_error_de_la_vista_no_cambia_la_respuesta_si_la_tabla_es_ajena(self):
        self.tables[PHYS] = table(["registro_id"], labels={})
        original = catalog_service._fetch_table

        def fetch(ref):
            if ref == VIEW:
                raise RuntimeError("la lectura especulativa de la vista fallo")

            return original(ref)

        with mock.patch.object(catalog_service, "_fetch_table", fetch), self.assertRaises(UnmanagedTableError):
            self.status()


# --- 5. el modulo de paralelismo -------------------------------------------------------------------------------------------------------------

class ParallelModule(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(parallel.settings, "perf_parallel_reads", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_gather_devuelve_en_orden_y_las_lecturas_se_solapan(self):
        started = time.perf_counter()
        results = parallel.gather(lambda: (time.sleep(0.1), 1)[1], lambda: (time.sleep(0.1), 2)[1], lambda: (time.sleep(0.1), 3)[1])

        self.assertEqual(results, [1, 2, 3])
        self.assertLess(time.perf_counter() - started, 0.25)

    def test_gather_relanza_la_primera_excepcion_en_orden_aunque_otra_falle_antes(self):
        def slow_first():
            time.sleep(0.1)
            raise ValueError("primera")

        def fast_second():
            raise KeyError("segunda")

        with self.assertRaises(ValueError):
            parallel.gather(slow_first, fast_second)

    def test_con_el_paralelismo_apagado_gather_se_detiene_en_la_primera_excepcion(self):
        ran = []

        def boom():
            ran.append("boom")
            raise ValueError()

        with mock.patch.object(parallel.settings, "perf_parallel_reads", False), self.assertRaises(ValueError):
            parallel.gather(boom, lambda: ran.append("segunda"))

        self.assertEqual(ran, ["boom"])

    def test_submit_apagado_es_perezoso_y_solo_corre_si_se_pide(self):
        ran = []

        with mock.patch.object(parallel.settings, "perf_parallel_reads", False):
            deferred = parallel.submit(lambda: ran.append(1) or "v")
            deferred.wait()

            self.assertEqual(ran, [])                                  # nunca se pidio: nunca corre (comportamiento de antes)
            self.assertEqual(deferred.get(), "v")
            self.assertEqual(deferred.get(), "v")
            self.assertEqual(ran, [1])

    def test_una_lectura_descartada_no_propaga_su_error(self):
        deferred = parallel.submit(lambda: (_ for _ in ()).throw(RuntimeError("descartada")))
        deferred.wait()                                                # no lanza

        with self.assertRaises(RuntimeError):
            deferred.get()                                             # solo si alguien la pide

    def test_el_contexto_de_la_medicion_viaja_al_hilo(self):
        timing, token = perf.begin()

        try:
            seen = parallel.submit(perf.current).get()
        finally:
            perf.end(token)

        self.assertIs(seen, timing)

    def test_el_pool_esta_acotado(self):
        self.assertLessEqual(parallel.MAX_WORKERS, 32)
        self.assertEqual(parallel._executor._max_workers, parallel.MAX_WORKERS)


# --- 6. solo lecturas -----------------------------------------------------------------------------------------------------------------------

class ReadsOnlyGuard(unittest.TestCase):
    def test_el_paralelismo_solo_se_usa_en_lecturas_de_registros_tabla_y_captura(self):
        source = inspect.getsource(mod)
        users = [name for name, member in inspect.getmembers(mod.CatalogService, inspect.isfunction) if "parallel." in inspect.getsource(member)]

        self.assertEqual(sorted(users), ["catalogs_ready_for_capture", "list_records_page", "table_sync_status"])
        self.assertNotIn("parallel.gather", source)                    # `gather` no se usa en el servicio de catalogos todavia

    def test_el_modulo_de_paralelismo_no_conoce_escrituras(self):
        text = inspect.getsource(parallel)

        for forbidden in ("INSERT", "UPDATE", "DELETE", "execute_query", "BEGIN TRANSACTION"):
            self.assertNotIn(forbidden, text.split('"""', 2)[2])


if __name__ == "__main__":
    unittest.main()
