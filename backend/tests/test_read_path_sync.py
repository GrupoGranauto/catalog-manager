"""Lecturas sobre un catalogo con campos de la metadata que aun no existen en la tabla fisica (pendiente de 'Actualizar tabla'). BigQuery simulado, sin red.

Antes, una busqueda, un filtro, los valores distintos de un filtro o una exportacion que referenciaban una columna ausente llegaban a BigQuery, que respondia BadRequest, y el usuario veia un
500 generico. Ahora el preflight por COLUMNAS REQUERIDAS responde 409 `table_out_of_sync` (el contrato de las escrituras) ANTES de consultar. Un `SELECT *` sin referencias dinamicas sigue
funcionando, una tabla inexistente sigue siendo 404 y un error de columna inexistente que aparezca por una carrera (despues del preflight) tambien se traduce a 409.

    python -m unittest discover -s tests -p "test_read_path_sync.py" -v
"""

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import BadRequest, NotFound

    from app.services import catalog_service as mod
    from app.services.catalog_service import CatalogIntegrityRejection, catalog_service
    from app.services.image_cleanup_service import image_cleanup_service
    from app.services.record_filters import build_condition, referenced_fields
    from app.utils.cache import metadata_cache

CAT = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
PHYS = "p.d.t"
OWNER = {"managed_by": "catalog-manager", "catalogo_id": CAT}
INTERNAL = ["fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por"]


def field(nombre, tipo="STRING", orden=1, **extra):
    return {"campo_id": f"id-{nombre}", "catalogo_id": CAT, "nombre_campo": nombre, "etiqueta": nombre, "tipo": tipo, "obligatorio": False, "orden": orden, "activo": True, **extra}


def table(columns, labels=OWNER):
    return SimpleNamespace(schema=[SimpleNamespace(name=n, field_type="STRING") for n in columns], labels=dict(labels), table_type="TABLE")


class World(unittest.TestCase):
    """Metadata: A, B, CAMPO_NUEVO. Tabla fisica: registro_id, A, B y las columnas internas (CAMPO_NUEVO aun no existe)."""

    def setUp(self):
        metadata_cache.clear()
        self.cat = {"catalogo_id": CAT, "organizacion_id": "orgA", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t", "permite_imagenes": False, "activo": True}
        self.fields = [field("A", orden=1), field("B", orden=2), field("CAMPO_NUEVO", orden=3)]
        self.tables = {PHYS: table(["registro_id", "A", "B", *INTERNAL])}
        self.queries = []
        self.query_error = None
        client = SimpleNamespace(get_table=self.get_table, query=self.query)

        for patcher in (
            mock.patch.object(mod.settings, "calculated_fields_enabled", False),
            mock.patch.object(mod.bigquery_service, "client", client),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.cat)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: [dict(f) for f in self.fields if f["activo"]]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def get_table(self, ref, *a, **k):
        if ref in self.tables:
            return self.tables[ref]

        raise NotFound(ref)

    def query(self, sql, job_config=None, **kwargs):
        self.queries.append(sql)

        if self.query_error is not None:
            raise self.query_error

        return SimpleNamespace(result=lambda: [{"total": 0, "matching": 0, "k": "x", "n": 1}])

    def data_queries(self):
        return [sql for sql in self.queries if "FROM `p.d.t`" in sql]

    def assertOutOfSync(self, call, mentions=None):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            call()

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.code, "table_out_of_sync")

        if mentions:
            self.assertIn(mentions, caught.exception.detail)

        self.assertEqual(self.data_queries(), [], "BigQuery no debe llegar a ejecutar la consulta invalida")


FILTER_NEW = [{"field": "CAMPO_NUEVO", "value": "x"}]
FILTER_OLD = [{"field": "A", "value": "x"}]


class MissingReferencedColumn(World):
    def test_filtro_por_columna_ausente_es_409(self):
        self.assertOutOfSync(lambda: catalog_service.list_records_page(CAT, filters=FILTER_NEW), "CAMPO_NUEVO")

    def test_get_records_con_filtro_ausente_es_409(self):
        self.assertOutOfSync(lambda: catalog_service.get_records(CAT, filters=FILTER_NEW), "CAMPO_NUEVO")

    def test_count_con_filtro_ausente_es_409(self):
        self.assertOutOfSync(lambda: catalog_service.count_records(CAT, filters=FILTER_NEW), "CAMPO_NUEVO")

    def test_filtro_de_cabecera_con_lista_de_valores_sobre_columna_ausente_es_409(self):
        self.assertOutOfSync(lambda: catalog_service.get_records(CAT, filters=[{"field": "CAMPO_NUEVO", "values": ["x"]}]))

    def test_valores_distintos_de_columna_ausente_es_409_y_no_consulta(self):
        self.assertOutOfSync(lambda: catalog_service.get_distinct_values(CAT, "CAMPO_NUEVO"), "CAMPO_NUEVO")

    def test_la_busqueda_referencia_todos_los_campos_y_tambien_es_409(self):
        self.assertOutOfSync(lambda: catalog_service.list_records_page(CAT, search="algo"), "CAMPO_NUEVO")

    def test_exportar_una_columna_ausente_es_409(self):
        self.assertOutOfSync(lambda: catalog_service.export_records(CAT, column_count=2, field_names=["A", "CAMPO_NUEVO"]), "CAMPO_NUEVO")

    def test_exportar_con_filtro_ausente_es_409(self):
        self.assertOutOfSync(lambda: catalog_service.export_records(CAT, filters=FILTER_NEW, column_count=1, field_names=["A"]))

    def test_el_mensaje_es_de_lectura_y_lista_solo_las_columnas_ausentes(self):
        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.get_distinct_values(CAT, "CAMPO_NUEVO")

        self.assertIn("consultar", caught.exception.detail)
        self.assertIn("CAMPO_NUEVO", caught.exception.detail)
        self.assertNotIn("A,", caught.exception.detail)

    def test_la_columna_interna_del_order_by_tambien_se_exige(self):
        self.tables[PHYS] = table(["registro_id", "A", "B"])                     # sin fecha_creacion

        self.assertOutOfSync(lambda: catalog_service.get_records(CAT), "fecha_creacion")


class StillAllowed(World):
    """La validacion es por columnas requeridas: no se bloquea una lectura que no referencia lo ausente."""

    def test_select_simple_sin_filtros_se_permite_aunque_falte_un_campo(self):
        catalog_service.list_records_page(CAT)

        self.assertTrue(self.data_queries(), "el listado simple si consulta la tabla")

    def test_filtro_por_una_columna_existente_se_permite(self):
        catalog_service.list_records_page(CAT, filters=FILTER_OLD)

        self.assertTrue(any("STRPOS" in sql for sql in self.data_queries()))

    def test_valores_distintos_de_una_columna_existente_se_permiten(self):
        self.assertEqual(catalog_service.get_distinct_values(CAT, "A")["truncated"], False)

    def test_exportar_solo_columnas_existentes_se_permite(self):
        catalog_service.export_records(CAT, column_count=2, field_names=["A", "B"])

        self.assertTrue(self.data_queries())

    def test_exportar_con_select_asterisco_no_exige_columnas_dinamicas(self):
        catalog_service.export_records(CAT, column_count=1)

        self.assertTrue(self.data_queries())

    def test_el_campo_calculado_no_necesita_columna_fisica(self):
        calculated = field("EDAD", "INT64", orden=4, calculado=True)

        catalog_service._assert_readable(self.cat, [calculated, self.fields[0]])           # no lanza: EDAD sale de la vista `__calc`


class SyncedCatalog(World):
    def setUp(self):
        super().setUp()
        self.tables[PHYS] = table(["registro_id", "A", "B", "CAMPO_NUEVO", *INTERNAL])

    def test_las_lecturas_normales_pasan(self):
        catalog_service.list_records_page(CAT)
        catalog_service.list_records_page(CAT, filters=FILTER_NEW)
        catalog_service.list_records_page(CAT, search="algo")
        catalog_service.get_distinct_values(CAT, "CAMPO_NUEVO")
        catalog_service.export_records(CAT, column_count=3, field_names=["A", "B", "CAMPO_NUEVO"])

        self.assertGreaterEqual(len(self.data_queries()), 5)


class MissingTable(World):
    """Sin tabla fisica el contrato no cambia: 404 controlado, nunca 409."""

    def setUp(self):
        super().setUp()
        self.tables.clear()

    def assertNotCreated(self, call):
        with self.assertRaises(HTTPException) as caught:
            call()

        self.assertEqual(caught.exception.status_code, 404)
        self.assertNotIsInstance(caught.exception, CatalogIntegrityRejection)
        self.assertIn("aun no ha sido creada", caught.exception.detail)

    def test_todas_las_lecturas_dan_404(self):
        self.assertNotCreated(lambda: catalog_service.list_records_page(CAT))
        self.assertNotCreated(lambda: catalog_service.list_records_page(CAT, filters=FILTER_NEW))
        self.assertNotCreated(lambda: catalog_service.get_distinct_values(CAT, "CAMPO_NUEVO"))
        self.assertNotCreated(lambda: catalog_service.export_records(CAT, column_count=1, field_names=["A"]))


class RaceAfterPreflight(World):
    """La tabla cambio entre el preflight y la consulta: solo un error de columna inexistente se traduce."""

    def setUp(self):
        super().setUp()
        self.tables[PHYS] = table(["registro_id", "A", "B", "CAMPO_NUEVO", *INTERNAL])          # el preflight pasa

    def test_unrecognized_name_se_traduce_a_409(self):
        self.query_error = BadRequest("Unrecognized name: CAMPO_NUEVO at [1:80]")

        with self.assertRaises(CatalogIntegrityRejection) as caught:
            catalog_service.count_records(CAT, filters=FILTER_NEW)

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, "table_out_of_sync"))

    def test_otro_badrequest_no_se_oculta(self):
        self.query_error = BadRequest("Syntax error: Unexpected keyword FROM at [1:10]")

        with self.assertRaises(BadRequest):
            catalog_service.count_records(CAT, filters=FILTER_NEW)

    def test_un_error_que_no_es_de_bigquery_tampoco_se_oculta(self):
        self.query_error = RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            catalog_service.count_records(CAT, filters=FILTER_NEW)


class ReferencedFields(unittest.TestCase):
    FIELDS = [field("A"), field("B", orden=2), field("C", orden=3)]

    def names(self, search=None, filters=None):
        return [f["nombre_campo"] for f in referenced_fields(self.FIELDS, search, filters)]

    def test_sin_busqueda_ni_filtros_no_referencia_nada(self):
        self.assertEqual(self.names(), [])

    def test_la_busqueda_referencia_todos(self):
        self.assertEqual(self.names(search="x"), ["A", "B", "C"])

    def test_un_filtro_referencia_su_campo_sin_distinguir_mayusculas_ni_repetir(self):
        self.assertEqual(self.names(filters=[{"field": "b", "value": "1"}, {"field": "B", "values": ["2"]}]), ["B"])

    def test_coincide_con_lo_que_construye_build_condition(self):
        filters = [{"field": "C", "value": "x"}]

        self.assertIn("`C`", build_condition(self.FIELDS, None, filters).sql)
        self.assertNotIn("`A`", build_condition(self.FIELDS, None, filters).sql)
        self.assertEqual(self.names(filters=filters), ["C"])


class ImageReferenceCheck(World):
    """El verificador de referencias de imagenes (limpieza al borrar registros) no consulta una columna IMAGEN que aun no existe: no puede tener referencias, y antes daba un 500."""

    def test_una_columna_de_imagen_ausente_se_omite(self):
        self.fields = [field("A"), field("FOTO", "IMAGEN", orden=2)]                         # FOTO esta en la metadata pero no en la tabla fisica

        self.assertFalse(image_cleanup_service._catalog_references(self.cat, "x.webp", None))
        self.assertEqual([sql for sql in self.queries if "COUNT(*)" in sql], [])

    def test_una_columna_de_imagen_existente_se_consulta(self):
        self.fields = [field("A"), field("FOTO", "IMAGEN", orden=2)]
        self.tables[PHYS] = table(["registro_id", "A", "FOTO", *INTERNAL])

        image_cleanup_service._catalog_references(self.cat, "x.webp", None)

        self.assertEqual(len([sql for sql in self.queries if "COUNT(*)" in sql]), 1)


if __name__ == "__main__":
    unittest.main()
