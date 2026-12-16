"""A-09: costo y volumen de las consultas BigQuery.

Cubre (1) la configuracion (fallo al arrancar), (2) presupuesto de bytes y etiquetas en TODA
consulta (se inspecciona el QueryJobConfig que recibe el cliente real, ya con la politica
aplicada), (3) paginacion / conteo / filtros en SQL, (4) exportacion acotada, (5) duplicados
sin leer la tabla completa y por lotes, (6) el error controlado por exceso de presupuesto.
Sin red: el cliente de BigQuery es un doble que registra las sentencias.

    python -m unittest discover -s tests -v
"""

import os
import unittest
from decimal import Decimal
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from google.api_core import exceptions as google_exceptions
from pydantic import ValidationError

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.routes import catalogs as catalogs_routes
    from app.routes import users as users_routes
    from app.services import bq_policy
    from app.services import catalog_import_service as import_mod
    from app.services import catalog_service as cat_mod
    from app.services.bigquery_service import bigquery_service
    from app.services.bq_policy import (
        MSG_BUDGET_EXCEEDED,
        GovernedClient,
        QueryBudgetExceeded,
        QueryLimits,
        build_job_config,
        job_labels,
        limits,
        safe_label_value,
        statement_kind,
    )
    from app.services.catalog_service import ExportTooLarge, catalog_service
    from app.services.record_filters import build_condition
    from app.utils.cache import metadata_cache

MiB = 1024 * 1024
GiB = 1024 * MiB
CAT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
ORG = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
REF = "p.d.t"
SUPER_ADMIN = {"usuario_id": "u1", "email": "root@x.mx", "is_super_admin": True, "roles": []}

FIELDS = [
    {"campo_id": "1", "nombre_campo": "NOMBRE", "etiqueta": "Nombre", "tipo": "STRING", "obligatorio": False, "orden": 1, "activo": True},
    {"campo_id": "2", "nombre_campo": "EDAD", "etiqueta": "Edad", "tipo": "INT64", "obligatorio": False, "orden": 2, "activo": True},
    {"campo_id": "3", "nombre_campo": "SUELDO", "etiqueta": "Sueldo", "tipo": "NUMERIC", "obligatorio": False, "orden": 3, "activo": True},
    {"campo_id": "4", "nombre_campo": "ALTA", "etiqueta": "Alta", "tipo": "DATE", "obligatorio": False, "orden": 4, "activo": True},
    {"campo_id": "5", "nombre_campo": "ACTIVO", "etiqueta": "Activo", "tipo": "BOOL", "obligatorio": False, "orden": 5, "activo": True},
    {"campo_id": "6", "nombre_campo": "FOTO", "etiqueta": "Foto", "tipo": "IMAGEN", "obligatorio": False, "orden": 6, "activo": True},
]


from audit_helpers import legacy_audit


def param_values(config) -> dict:
    return {p.name: (p.values if hasattr(p, "values") else p.value) for p in config.query_parameters}


# --- Dobles ----------------------------------------------------------------------------------


class InnerJob:
    def __init__(self, rows=None, error=None, affected=1):
        self._rows, self._error = rows if rows is not None else [], error
        self.num_dml_affected_rows = affected

    def result(self):
        if self._error:
            raise self._error

        return self._rows


class _Column:
    def __init__(self, name):
        self.name, self.field_type = name, "STRING"


class ManagedTable:
    labels = {"managed_by": "catalog-manager", "catalogo_id": CAT}
    # Tabla fisica completa (el preflight de escritura exige que existan las columnas del DML).
    schema = [_Column(name) for name in ("registro_id", *[f["nombre_campo"] for f in FIELDS], "fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")]


class Inner:
    """Cliente de BigQuery "de verdad" (lo que hay DENTRO del GovernedClient): registra cada
    consulta con el QueryJobConfig definitivo y responde segun `handler`."""

    def __init__(self, handler=None, error=None):
        self.handler = handler or (lambda sql, params: [])
        self.error = error
        self.queries: list[tuple[str, object]] = []

    def get_table(self, ref):
        return ManagedTable()

    def query(self, sql, job_config=None, **kwargs):
        self.queries.append((" ".join(sql.split()), job_config))

        if self.error:
            return InnerJob(error=self.error)

        return InnerJob(self.handler(" ".join(sql.split()), param_values(job_config) if job_config else {}))

    def last(self):
        return self.queries[-1]

    def sql_of(self, text):
        return [q for q in self.queries if text in q[0]]


class CostBase(unittest.TestCase):
    def setUp(self):
        self.inner = Inner()
        self.catalog = {
            "catalogo_id": CAT, "organizacion_id": ORG, "nombre": "C", "proyecto_bigquery": "p",
            "dataset_bigquery": "d", "tabla_bigquery": "t", "permite_imagenes": False,
            "campo_nombre_imagen": None, "ruta_imagenes": None, "activo": True,
        }
        self.audit = []

        patchers = [
            mock.patch.object(bigquery_service, "client", GovernedClient(self.inner, "catalog_manager")),
            mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(self.catalog)),
            mock.patch.object(catalog_service, "get_catalog_fields", lambda cid: list(FIELDS)),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda cid: ORG),
            mock.patch.object(catalogs_routes.audit_service, "event", legacy_audit(self.audit)),
        ]

        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

        metadata_cache.clear()
        self.addCleanup(metadata_cache.clear)

    def config_of(self, text):
        return self.inner.sql_of(text)[-1][1]


# ---------------------------------------------------------------------------
# 1) Configuracion segura
# ---------------------------------------------------------------------------
class Configuration(unittest.TestCase):
    def build(self, **env):
        with mock.patch.dict(os.environ, env):
            return QueryLimits(_env_file=None)

    def test_valores_por_defecto(self):
        defaults = self.build()

        self.assertEqual(defaults.bq_metadata_max_bytes, 100 * MiB)
        self.assertEqual(defaults.bq_list_max_bytes, 1 * GiB)
        self.assertEqual(defaults.bq_count_max_bytes, 1 * GiB)
        self.assertEqual(defaults.bq_detail_max_bytes, 1 * GiB)
        self.assertEqual(defaults.bq_distinct_max_bytes, 512 * MiB)
        self.assertEqual(defaults.bq_duplicate_max_bytes, 512 * MiB)
        self.assertEqual(defaults.bq_export_max_bytes, 2 * GiB)
        self.assertEqual(defaults.bq_dml_max_bytes, 2 * GiB)
        self.assertEqual((defaults.default_page_size, defaults.max_page_size), (50, 200))
        self.assertEqual(defaults.max_export_rows, 50_000)
        self.assertEqual(bq_policy.DUPLICATE_BATCH_SIZE, 5_000)

    def test_se_puede_ajustar_por_entorno(self):
        configured = self.build(BQ_LIST_MAX_BYTES=str(3 * GiB), MAX_PAGE_SIZE="500", DEFAULT_PAGE_SIZE="100", MAX_EXPORT_ROWS="100000")

        self.assertEqual(configured.bq_list_max_bytes, 3 * GiB)
        self.assertEqual((configured.default_page_size, configured.max_page_size, configured.max_export_rows), (100, 500, 100_000))

    def test_valores_invalidos_o_que_equivalen_a_ilimitado_impiden_arrancar(self):
        invalid = [
            {"BQ_LIST_MAX_BYTES": "0"}, {"BQ_LIST_MAX_BYTES": "-1"}, {"BQ_EXPORT_MAX_BYTES": "abc"},
            {"BQ_DML_MAX_BYTES": ""}, {"BQ_METADATA_MAX_BYTES": "none"},
            {"BQ_DETAIL_MAX_BYTES": str(10 ** 18)},                       # "casi ilimitado"
            {"BQ_COUNT_MAX_BYTES": str(2 * 1024 * GiB)},                   # mas de 1 TiB
            {"MAX_PAGE_SIZE": "0"}, {"MAX_PAGE_SIZE": "-5"}, {"MAX_PAGE_SIZE": "100000"},
            {"DEFAULT_PAGE_SIZE": "0"}, {"DEFAULT_PAGE_SIZE": "500"},      # por encima de MAX_PAGE_SIZE
            {"MAX_EXPORT_ROWS": "0"}, {"MAX_EXPORT_ROWS": "-1"}, {"MAX_EXPORT_ROWS": "99999999"},
        ]

        for env in invalid:
            with self.subTest(env=env), self.assertRaises(ValidationError):
                self.build(**env)

    def test_no_existe_forma_de_pedir_sin_limite(self):
        for name in ("bq_list_max_bytes", "bq_dml_max_bytes", "bq_export_max_bytes"):
            field = QueryLimits.model_fields[name]

            self.assertTrue(any(getattr(m, "gt", None) == 0 for m in field.metadata))
            self.assertTrue(any(getattr(m, "le", None) for m in field.metadata))


# ---------------------------------------------------------------------------
# 2) Politica del cliente: presupuesto y etiquetas en TODA consulta
# ---------------------------------------------------------------------------
class GovernedClientPolicy(unittest.TestCase):
    def setUp(self):
        self.inner = Inner()
        self.client = GovernedClient(self.inner, "catalog_manager")

    def configs(self):
        return self.inner.last()[1]

    def test_cualquier_select_sale_con_presupuesto_y_etiquetas_aunque_no_las_pida(self):
        self.client.query("SELECT 1 FROM `p.d.t`")
        config = self.configs()

        self.assertEqual(config.maximum_bytes_billed, limits.bq_list_max_bytes)
        self.assertEqual(config.labels, {"app": "catalog-manager", "cm_protocol": "lk2", "operation": "data-read"})

    def test_las_consultas_de_metadatos_tienen_un_presupuesto_menor(self):
        self.client.query("SELECT * FROM `base-maestra-gn.catalog_manager.catalogos` WHERE x = 1")
        config = self.configs()

        self.assertEqual(config.maximum_bytes_billed, limits.bq_metadata_max_bytes)
        self.assertLess(config.maximum_bytes_billed, limits.bq_list_max_bytes)
        self.assertEqual(config.labels["operation"], "metadata-read")

    def test_dml_con_su_presupuesto_y_ddl_sin_presupuesto_pero_con_etiqueta(self):
        for sql in ("INSERT INTO `p.d.t` (a) VALUES (1)", "UPDATE `p.d.t` SET a = 1 WHERE b = 2",
                    "DELETE FROM `p.d.t` WHERE a = 1", "MERGE `p.d.t` T USING x ON TRUE WHEN MATCHED THEN DELETE"):
            self.client.query(sql)
            self.assertEqual(self.configs().maximum_bytes_billed, limits.bq_dml_max_bytes, sql)
            self.assertEqual(self.configs().labels["operation"], "dml")

        for sql in ("CREATE TABLE `p.d.t` (a STRING)", "ALTER TABLE `p.d.t` ADD COLUMN b STRING", "DROP TABLE `p.d.t`"):
            self.client.query(sql)
            self.assertIsNone(self.configs().maximum_bytes_billed, sql)
            self.assertEqual(self.configs().labels, {"app": "catalog-manager", "cm_protocol": "lk2", "operation": "ddl"})

    def test_lo_que_configura_el_llamador_se_respeta(self):
        config = build_job_config(bq_policy.OP_EXPORT, query_parameters=[], organization_id=ORG, catalog_id=CAT)
        self.client.query("SELECT * FROM `p.d.t`", job_config=config)

        sent = self.configs()
        self.assertEqual(sent.maximum_bytes_billed, limits.bq_export_max_bytes)
        self.assertEqual(sent.labels, {"app": "catalog-manager", "cm_protocol": "lk2", "operation": "export-records",
                                       "organization": ORG, "catalog": CAT})

    def test_clasificacion_de_sentencias(self):
        cases = {
            "select 1": "read", "  WITH a AS (SELECT 1) SELECT * FROM a": "read", "-- hola\nSELECT 1": "read",
            "/* x */ INSERT INTO t VALUES (1)": "dml", "update t set a=1": "dml", "DELETE FROM t": "dml",
            "create table t (a int64)": "ddl", "DROP TABLE t": "ddl", "alter table t add column b string": "ddl",
            "": "read",
        }

        for sql, expected in cases.items():
            self.assertEqual(statement_kind(sql), expected, sql)

    def test_el_cliente_real_del_servicio_esta_envuelto(self):
        # bigquery_service.client es un GovernedClient: no hay forma de saltarse la politica
        # usando bigquery_service.client.query(...).
        from app.services.bigquery_service import BigQueryService

        with mock.patch("app.services.bigquery_service.bigquery.Client"):
            service = BigQueryService()

        self.assertIsInstance(service.client, GovernedClient)

    def test_los_metodos_que_no_son_query_se_delegan(self):
        self.assertIsInstance(self.client.get_table("p.d.t"), ManagedTable)

    def test_el_job_expone_lo_que_el_codigo_existente_usa(self):
        job = self.client.query("DELETE FROM `p.d.t` WHERE a = 1")
        job.result()

        self.assertEqual(job.num_dml_affected_rows, 1)


class JobLabels(unittest.TestCase):
    def test_etiquetas_seguras(self):
        labels = job_labels("list-records", ORG, CAT)

        self.assertEqual(labels, {"app": "catalog-manager", "operation": "list-records",
                                  "organization": ORG, "catalog": CAT})

    def test_valores_que_no_son_validos_no_se_incluyen(self):
        labels = job_labels("export-records", "Mi Organizacion!", "usuario@correo.mx")

        self.assertEqual(labels, {"app": "catalog-manager", "operation": "export-records"})

        for value in ("a/b", "x" * 64, "ñandú", 'a"b', "", None, "juan@x.mx", "tel:555"):
            self.assertIsNone(safe_label_value(value), repr(value))

        self.assertEqual(safe_label_value("Mena Group"), "mena-group")

    def test_nunca_llevan_correos_ni_datos_de_usuarios(self):
        labels = job_labels("get-record", "org-1", "cat-1")

        for value in labels.values():
            self.assertNotIn("@", value)


# ---------------------------------------------------------------------------
# 3) Error controlado al exceder el presupuesto
# ---------------------------------------------------------------------------
BUDGET_ERROR = google_exceptions.BadRequest(
    "Query exceeded limit for bytes billed: 1073741824. 5368709120 or higher required.",
    errors=[{"reason": "bytesBilledLimitExceeded", "message": "bytes billed"}],
)


class BudgetExceeded(CostBase):
    def test_se_traduce_a_422_generico_sin_detalles(self):
        self.inner.error = BUDGET_ERROR

        with self.assertRaises(HTTPException) as ctx:
            catalog_service.get_records(CAT)

        self.assertIsInstance(ctx.exception, QueryBudgetExceeded)
        self.assertEqual((ctx.exception.status_code, ctx.exception.detail), (422, MSG_BUDGET_EXCEEDED))

        for leak in ("bytes", "1073741824", "5368709120", "p.d.t", "SELECT", "base-maestra"):
            self.assertNotIn(leak, ctx.exception.detail)

    def test_la_ruta_responde_422_y_deja_constancia_sin_sql(self):
        self.inner.error = BUDGET_ERROR

        with self.assertRaises(HTTPException) as ctx:
            catalogs_routes.get_catalog_records(catalog_id=CAT, current_user=SUPER_ADMIN)

        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(len(self.audit), 1)
        self.assertEqual(self.audit[0]["accion"], "QUERY_REJECTED_LIMIT")
        self.assertEqual(self.audit[0]["campo"], "list-records")
        self.assertNotIn("SELECT", str(self.audit[0]))
        self.assertNotIn("p.d.t", str(self.audit[0]))

    def test_exportar_y_valores_distintos_tambien(self):
        self.inner.error = BUDGET_ERROR

        for call in (
            lambda: catalogs_routes.export_catalog_records(catalog_id=CAT, format="csv", columns=None, filters=None,
                                                           search=None, current_user=SUPER_ADMIN),
            lambda: catalogs_routes.get_catalog_distinct_values(catalog_id=CAT, field="NOMBRE", current_user=SUPER_ADMIN),
        ):
            with self.assertRaises(HTTPException) as ctx:
                call()

            self.assertEqual(ctx.exception.status_code, 422)

        self.assertEqual([a["campo"] for a in self.audit], ["export-records", "distinct-values"])

    def test_otros_errores_de_bigquery_no_se_confunden_con_el_presupuesto(self):
        self.inner.error = google_exceptions.BadRequest("Syntax error", errors=[{"reason": "invalidQuery"}])

        with self.assertRaises(google_exceptions.BadRequest):
            catalog_service.get_records(CAT)

    def test_el_presupuesto_se_pasa_a_bigquery_para_que_el_servidor_lo_haga_cumplir(self):
        catalog_service.get_records(CAT)

        self.assertEqual(self.inner.last()[1].maximum_bytes_billed, limits.bq_list_max_bytes)
        self.assertGreater(limits.bq_list_max_bytes, 0)


# ---------------------------------------------------------------------------
# 4) Paginacion en BigQuery
# ---------------------------------------------------------------------------
def paged_handler(total_rows, served):
    """BigQuery simulado de una tabla de `total_rows` registros (mas nuevos primero). Aplica
    LIMIT/OFFSET con los PARAMETROS; `served` cuenta las filas que realmente se devuelven."""

    def handler(sql, params):
        if "COUNT(*)" in sql:
            return [{"total": total_rows, "matching": total_rows}]

        if "LIMIT @page_limit" in sql:
            start = params["page_offset"]
            rows = [{"registro_id": f"r{i:03}", "NOMBRE": f"N{i}"} for i in range(total_rows - start, max(total_rows - start - params["page_limit"], 0), -1)]
            served.append(len(rows))
            return rows

        return []

    return handler


class Pagination(CostBase):
    def test_pagina_por_defecto_y_sql_con_limit_offset_parametrizados(self):
        served = []
        self.inner.handler = paged_handler(250, served)

        rows = catalog_service.get_records(CAT)

        sql, config = self.inner.last()
        values = param_values(config)

        self.assertEqual(len(rows), limits.default_page_size)
        self.assertIn("LIMIT @page_limit OFFSET @page_offset", sql)
        self.assertIn("ORDER BY fecha_creacion DESC, registro_id DESC", sql)
        self.assertEqual((values["page_limit"], values["page_offset"]), (50, 0))
        self.assertNotRegex(sql, r"LIMIT \d|OFFSET \d")            # nunca interpolados
        self.assertEqual(served, [50])

    def test_pagina_2_de_250_registros_solo_materializa_esa_pagina(self):
        served = []
        self.inner.handler = paged_handler(250, served)

        with mock.patch.object(limits, "max_page_size", 100):
            page = catalog_service.get_records(CAT, limit=100, offset=100)

        self.assertEqual(len(page), 100)
        self.assertEqual(page[0]["registro_id"], "r150")             # 250 - 100 = 150 (mas nuevo de la pagina 2)
        self.assertEqual(page[-1]["registro_id"], "r051")
        self.assertEqual(served, [100], "BigQuery devolvio 100 filas, no 250 para recortar en Python")

    def test_ultima_pagina_parcial(self):
        served = []
        self.inner.handler = paged_handler(250, served)

        with mock.patch.object(limits, "max_page_size", 100):
            page = catalog_service.get_records(CAT, limit=100, offset=200)

        self.assertEqual(len(page), 50)

    def test_limites_de_limit_y_offset(self):
        self.inner.handler = paged_handler(250, [])

        ok = [(None, 0), (1, 0), (limits.max_page_size, 0), (50, 0), (50, 1), (50, bq_policy.MAX_OFFSET)]
        for limit, offset in ok:
            with self.subTest(limit=limit, offset=offset):
                catalog_service.get_records(CAT, limit=limit, offset=offset)

        bad = [(0, 0), (-1, 0), (limits.max_page_size + 1, 0), (1_000_000, 0), (50, -1), (50, bq_policy.MAX_OFFSET + 1),
               ("50", 0), (50, "0"), (True, 0), (50, True), (1.5, 0)]
        before = len(self.inner.queries)

        for limit, offset in bad:
            with self.subTest(limit=limit, offset=offset), self.assertRaises(HTTPException) as ctx:
                catalog_service.get_records(CAT, limit=limit, offset=offset)

            self.assertEqual(ctx.exception.status_code, 400)

        self.assertEqual(len(self.inner.queries), before, "un limit/offset invalido no llega a BigQuery")

    def test_en_la_ruta_limit_y_offset_invalidos_son_400(self):
        for limit, offset in ((0, 0), (-5, 0), (10_000_000, 0), (50, -1)):
            with self.assertRaises(HTTPException) as ctx:
                catalogs_routes.get_catalog_records(catalog_id=CAT, limit=limit, offset=offset, current_user=SUPER_ADMIN)

            self.assertEqual(ctx.exception.status_code, 400, (limit, offset))

        self.assertEqual(self.inner.queries, [])

    def test_no_existe_una_lectura_sin_limite(self):
        import inspect

        parameters = inspect.signature(catalog_service.get_records).parameters

        self.assertIn("limit", parameters)
        self.assertIsNone(parameters["limit"].default)               # None = pagina por defecto, no "todo"

        for call in (lambda: catalog_service.get_records(CAT, limit=None), lambda: catalog_service.get_records(CAT)):
            self.inner.handler = paged_handler(250, [])
            call()
            self.assertIn("LIMIT @page_limit", self.inner.last()[0])


class RecordsPage(CostBase):
    def test_la_ruta_devuelve_pagina_y_conteos_con_dos_consultas_acotadas(self):
        served = []
        self.inner.handler = paged_handler(250, served)

        result = catalogs_routes.get_catalog_records(catalog_id=CAT, limit=10, offset=20, current_user=SUPER_ADMIN)

        self.assertEqual((result["total"], result["total_unfiltered"], result["limit"], result["offset"]), (250, 250, 10, 20))
        self.assertEqual(len(result["data"]), 10)
        self.assertEqual(served, [10])
        self.assertEqual([("COUNT(*)" in q[0], "LIMIT @page_limit" in q[0]) for q in self.inner.queries],
                         [(True, False), (False, True)])

    def test_si_el_offset_ya_esta_fuera_del_resultado_no_se_consulta_la_pagina(self):
        self.inner.handler = paged_handler(30, [])

        result = catalogs_routes.get_catalog_records(catalog_id=CAT, limit=10, offset=100, current_user=SUPER_ADMIN)

        self.assertEqual(result["data"], [])
        self.assertEqual(len(self.inner.queries), 1)                   # solo el conteo

    def test_tabla_vacia(self):
        self.inner.handler = lambda sql, params: [{"total": 0}]

        result = catalogs_routes.get_catalog_records(catalog_id=CAT, current_user=SUPER_ADMIN)

        self.assertEqual((result["total"], result["data"]), (0, []))

    def test_las_rutas_siguen_exigiendo_permiso(self):
        viewer_other_org = {"usuario_id": "u", "email": "x@x.mx", "is_super_admin": False,
                            "roles": [{"organizacion_id": "otra", "rol": "VIEWER"}]}

        with self.assertRaises(HTTPException) as ctx:
            catalogs_routes.get_catalog_records(catalog_id=CAT, current_user=viewer_other_org)

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(self.inner.queries, [])


# ---------------------------------------------------------------------------
# 5) Conteo
# ---------------------------------------------------------------------------
class Counting(CostBase):
    def test_sin_filtros_es_un_count_simple(self):
        self.inner.handler = lambda sql, params: [{"total": 1234}]

        counts = catalog_service.count_records(CAT)

        sql, config = self.inner.last()
        self.assertEqual(counts, {"total": 1234, "matching": 1234})
        self.assertEqual(sql, f"SELECT COUNT(*) AS total FROM `{REF}`")
        self.assertEqual(config.maximum_bytes_billed, limits.bq_count_max_bytes)
        self.assertEqual(config.labels["operation"], "count-records")

    def test_con_filtros_cuenta_en_una_sola_consulta_las_dos_cifras(self):
        self.inner.handler = lambda sql, params: [{"total": 1000, "matching": 7}]

        counts = catalog_service.count_records(CAT, search="ana", filters=[{"field": "EDAD", "min": "18"}])

        sql, config = self.inner.last()
        self.assertEqual(counts, {"total": 1000, "matching": 7})
        self.assertIn("COUNTIF(", sql)
        self.assertEqual(len(self.inner.queries), 1)
        self.assertEqual(sum(1 for _ in self.inner.queries), 1)
        self.assertEqual(config.maximum_bytes_billed, limits.bq_count_max_bytes)


# ---------------------------------------------------------------------------
# 6) Busqueda y filtros en SQL, parametrizados y ANTES del LIMIT
# ---------------------------------------------------------------------------
class FiltersInSql(CostBase):
    def run_page(self, search=None, filters=None):
        self.inner.handler = lambda sql, params: []
        catalog_service.get_records(CAT, limit=10, offset=20, search=search, filters=filters)

        return self.inner.last()

    def test_search_filters_limit_y_offset_se_combinan_y_el_where_va_antes_del_limit(self):
        sql, config = self.run_page(
            search="Ana", filters=[{"field": "EDAD", "min": "18", "max": "65"}, {"field": "NOMBRE", "value": "lo"}])

        self.assertIn("WHERE", sql)
        self.assertLess(sql.index("WHERE"), sql.index("ORDER BY"))
        self.assertLess(sql.index("ORDER BY"), sql.index("LIMIT @page_limit"))
        self.assertLess(sql.index("WHERE"), sql.index("LIMIT @page_limit"))

        values = param_values(config)
        self.assertEqual((values["page_limit"], values["page_offset"]), (10, 20))
        self.assertEqual(values["q1"], "ana")                                   # busqueda en minusculas
        self.assertIn(Decimal("18"), values.values())
        self.assertIn(Decimal("65"), values.values())
        self.assertIn("lo", values.values())

    def test_busqueda_en_todos_los_campos(self):
        sql, _ = self.run_page(search="x")

        for name in ("NOMBRE", "EDAD", "SUELDO", "ALTA", "ACTIVO", "FOTO"):
            self.assertIn(f"CAST(`{name}` AS STRING)", sql)

        self.assertEqual(sql.count("STRPOS("), len(FIELDS))

    def test_ningun_valor_del_usuario_entra_al_sql(self):
        attack = "'; DROP TABLE x; -- \\"
        sql, config = self.run_page(search=attack, filters=[
            {"field": "NOMBRE", "value": attack, "values": [attack, "o' OR '1'='1"]},
            {"field": "ALTA", "from": "2026-01-01", "to": "2026-12-31"},
        ])

        for fragment in ("DROP", "OR '1'", "2026-01-01", "x;", attack):
            self.assertNotIn(fragment, sql)

        values = param_values(config)
        self.assertIn(attack.lower(), values.values())
        self.assertTrue(any(isinstance(v, list) and attack in v for v in values.values()))

    def test_tipos_de_filtro(self):
        _, config = self.run_page(filters=[
            {"field": "ALTA", "from": "2026-01-01", "to": "2026-06-30"},
            {"field": "SUELDO", "min": "10.5", "max": "99"},
            {"field": "ACTIVO", "value": "true"},
            {"field": "NOMBRE", "values": ["Ana", "Beto", ""]},
        ])
        sql = self.inner.last()[0]

        self.assertIn("CAST(`ALTA` AS DATE) >=", sql)
        self.assertIn("CAST(`ALTA` AS DATE) <=", sql)
        self.assertIn("`SUELDO` >=", sql)
        self.assertIn("`SUELDO` <=", sql)
        self.assertIn("`ACTIVO` =", sql)
        self.assertIn("IFNULL(CAST(`NOMBRE` AS STRING), '') IN UNNEST(", sql)

        kinds = {p.name: type(p).__name__ for p in config.query_parameters}
        self.assertIn("ArrayQueryParameter", kinds.values())

        by_type = {getattr(p, "type_", None) or getattr(p, "array_type", None) for p in config.query_parameters}
        self.assertTrue({"DATE", "NUMERIC", "BOOL", "STRING"} <= by_type)

    def test_lista_de_valores_vacia_no_muestra_nada(self):
        sql, config = self.run_page(filters=[{"field": "NOMBRE", "values": []}])

        self.assertIn("IN UNNEST(", sql)
        self.assertEqual([v for v in param_values(config).values() if isinstance(v, list)], [[]])

    def test_filtros_invalidos_son_400_y_no_llegan_a_bigquery(self):
        bad = [
            [{"field": "NO_EXISTE", "value": "x"}],
            [{"field": "ALTA", "from": "no-es-fecha"}],
            [{"field": "ALTA", "from": "2026-12-31", "to": "2026-01-01"}],
            [{"field": "EDAD", "min": "abc"}],
            [{"field": "EDAD", "min": "10", "max": "5"}],
            [{"field": "SUELDO", "min": "1" + "0" * 40}],
            [{"field": "SUELDO", "min": "0.0000000001"}],
            [{"field": "NOMBRE", "values": [str(i) for i in range(bq_policy.MAX_FILTER_VALUES + 1)]}],
            ["no es un dict"],
            [{"field": "NOMBRE", "value": "x"}] * (bq_policy.MAX_FILTERS + 1),
        ]

        for filters in bad:
            with self.subTest(filters=str(filters)[:60]), self.assertRaises(HTTPException) as ctx:
                catalog_service.get_records(CAT, filters=filters)

            self.assertEqual(ctx.exception.status_code, 400)

        with self.assertRaises(HTTPException):
            catalog_service.get_records(CAT, search="x" * (bq_policy.MAX_SEARCH_LENGTH + 1))

        self.assertEqual(self.inner.queries, [])

    def test_columnas_con_nombres_peligrosos_se_rechazan(self):
        fields = [{"nombre_campo": "A`; DROP", "tipo": "STRING"}]

        with self.assertRaises(HTTPException):
            build_condition(fields, "x", None)

    def test_los_filtros_de_la_url_se_acotan(self):
        route = catalogs_routes.get_catalog_records

        for raw in ("x" * (bq_policy.MAX_FILTERS_PARAM_LENGTH + 1), "{no json", '{"a": 1}', '"texto"'):
            with self.assertRaises(HTTPException) as ctx:
                route(catalog_id=CAT, filters=raw, current_user=SUPER_ADMIN)

            self.assertEqual(ctx.exception.status_code, 400, raw[:20])

        self.assertEqual(self.inner.queries, [])


# ---------------------------------------------------------------------------
# 7) Detalle, valores distintos y presupuestos por operacion
# ---------------------------------------------------------------------------
class DetailAndDistinct(CostBase):
    def test_detalle_where_limit_1_con_presupuesto_y_etiquetas(self):
        self.inner.handler = lambda sql, params: [{"registro_id": "r1", "NOMBRE": "Ana"}]

        record = catalog_service.get_record(CAT, "r1")

        sql, config = self.inner.last()
        self.assertEqual(record["registro_id"], "r1")
        self.assertIn("WHERE registro_id = @registro_id", sql)
        self.assertIn("LIMIT 1", sql)
        self.assertEqual(param_values(config), {"registro_id": "r1"})
        self.assertEqual(config.maximum_bytes_billed, limits.bq_detail_max_bytes)
        self.assertEqual(config.labels, {"app": "catalog-manager", "cm_protocol": "lk2", "operation": "get-record",
                                         "organization": ORG, "catalog": CAT})

    def test_valores_distintos_leen_una_columna_y_estan_acotados(self):
        rows = [{"k": f"v{i}", "n": i + 1} for i in range(bq_policy.MAX_DISTINCT_VALUES + 1)]
        self.inner.handler = lambda sql, params: rows

        result = catalog_service.get_distinct_values(CAT, "nombre")

        sql, config = self.inner.last()
        self.assertEqual(len(result["values"]), bq_policy.MAX_DISTINCT_VALUES)
        self.assertTrue(result["truncated"])
        self.assertIn("GROUP BY k", sql)
        self.assertIn("LIMIT @max_values", sql)
        self.assertNotIn("SELECT *", sql)
        self.assertEqual(param_values(config)["max_values"], bq_policy.MAX_DISTINCT_VALUES + 1)
        self.assertEqual(config.maximum_bytes_billed, limits.bq_distinct_max_bytes)
        self.assertEqual(config.labels["operation"], "distinct-values")

    def test_valores_distintos_columna_invalida_o_imagen(self):
        for name in ("NO_EXISTE", "FOTO", "", "x`; DROP"):
            with self.assertRaises(HTTPException) as ctx:
                catalog_service.get_distinct_values(CAT, name)

            self.assertEqual(ctx.exception.status_code, 400)

        self.assertEqual(self.inner.queries, [])

    def test_la_ruta_distinct_va_antes_que_la_de_detalle(self):
        paths = [r.path for r in catalogs_routes.router.routes if "records" in r.path]

        self.assertLess(paths.index("/catalogs/{catalog_id}/records/distinct"),
                        paths.index("/catalogs/{catalog_id}/records/{registro_id}"))

    def test_toda_lectura_de_datos_tiene_presupuesto_y_etiquetas(self):
        self.inner.handler = lambda sql, params: [{"total": 1, "matching": 1, "k": "a", "n": 1, "registro_id": "r"}]

        catalog_service.get_records(CAT)
        catalog_service.count_records(CAT)
        catalog_service.get_record(CAT, "r1")
        catalog_service.get_distinct_values(CAT, "NOMBRE")
        catalog_service.export_records(CAT, column_count=3)

        expected = {"list-records", "count-records", "get-record", "distinct-values", "export-records"}
        self.assertEqual({c.labels["operation"] for _, c in self.inner.queries}, expected)

        for sql, config in self.inner.queries:
            self.assertIsNotNone(config.maximum_bytes_billed, sql)
            self.assertGreater(config.maximum_bytes_billed, 0)
            self.assertEqual(config.labels["app"], "catalog-manager")
            self.assertEqual(config.labels["organization"], ORG)

    def test_dml_por_registro_con_presupuesto_dml_y_etiquetas(self):
        catalog_service.create_record(CAT, {"NOMBRE": "Ana"}, user="u")
        catalog_service.update_record(CAT, "r1", {"NOMBRE": "Beto"}, user="u")
        catalog_service.update_image_field(CAT, "r1", "FOTO", "ana.png", user="u")
        catalog_service.delete_record(CAT, "r1")

        ops = [c.labels["operation"] for sql, c in self.inner.queries]
        self.assertEqual(ops, ["record-insert", "record-update", "record-update", "record-delete"])

        for sql, config in self.inner.queries:
            self.assertEqual(config.maximum_bytes_billed, limits.bq_dml_max_bytes, sql)
            self.assertEqual(config.labels["catalog"], CAT)
            self.assertTrue(config.query_parameters, "siguen parametrizadas")

    def test_ddl_lleva_etiqueta_y_no_presupuesto(self):
        self.inner.get_table = lambda ref: (_ for _ in ()).throw(google_exceptions.NotFound(ref))
        catalog_service.create_physical_table(CAT)

        sql, config = self.inner.last()
        self.assertTrue(sql.startswith("CREATE TABLE"))
        self.assertIsNone(config.maximum_bytes_billed)
        self.assertEqual(config.labels["operation"], "ddl")


# ---------------------------------------------------------------------------
# 8) Exportacion acotada
# ---------------------------------------------------------------------------
class LazyRows:
    """Resultado "enorme" que se genera bajo demanda y cuenta cuantas filas se leyeron."""

    def __init__(self, total):
        self.total, self.consumed = total, 0

    def __iter__(self):
        for i in range(self.total):
            self.consumed += 1
            yield {"registro_id": f"r{i}", "NOMBRE": f"N{i}"}


class Export(CostBase):
    def export(self, rows, max_rows=5, columns=2):
        self.inner.handler = lambda sql, params: rows

        with mock.patch.object(limits, "max_export_rows", max_rows):
            return catalog_service.export_records(CAT, column_count=columns)

    def test_limites_menos_uno_exacto_y_mas_uno(self):
        self.assertEqual(len(self.export([{"registro_id": str(i)} for i in range(4)])), 4)
        self.assertEqual(len(self.export([{"registro_id": str(i)} for i in range(5)])), 5)

        with self.assertRaises(ExportTooLarge) as ctx:
            self.export([{"registro_id": str(i)} for i in range(6)])

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("5 registros", ctx.exception.detail)

    def test_el_exceso_se_detecta_sin_materializar_la_tabla(self):
        lazy = LazyRows(5_000_000)

        with self.assertRaises(ExportTooLarge):
            self.export(lazy, max_rows=5)

        self.assertEqual(lazy.consumed, 6, "se corto al pasar el maximo; no se descargaron 5 000 000 de filas")

    def test_la_consulta_pide_maximo_mas_uno_y_va_con_presupuesto_de_exportacion(self):
        self.export([], max_rows=5)

        sql, config = self.inner.last()
        self.assertEqual(param_values(config)["export_limit"], 6)
        self.assertIn("LIMIT @export_limit", sql)
        self.assertIn("ORDER BY fecha_creacion ASC, registro_id ASC", sql)
        self.assertEqual(config.maximum_bytes_billed, limits.bq_export_max_bytes)
        self.assertEqual(config.labels["operation"], "export-records")

    def test_el_limite_de_celdas_reduce_las_filas_con_muchas_columnas(self):
        self.assertEqual(catalog_service.export_max_rows(1), limits.max_export_rows)
        self.assertEqual(catalog_service.export_max_rows(20), min(limits.max_export_rows, bq_policy.MAX_EXPORT_CELLS // 20))
        self.assertEqual(catalog_service.export_max_rows(200), 5_000)
        self.assertGreaterEqual(catalog_service.export_max_rows(10_000), 1)

    def test_export_aplica_busqueda_y_filtros_en_sql_antes_del_limit(self):
        self.inner.handler = lambda sql, params: []

        catalog_service.export_records(CAT, search="ana", filters=[{"field": "EDAD", "min": "18"}], column_count=2)

        sql = self.inner.last()[0]
        self.assertLess(sql.index("WHERE"), sql.index("LIMIT @export_limit"))
        self.assertEqual(sql.count("STRPOS("), len(FIELDS))

    def test_la_ruta_de_export_rechaza_y_deja_constancia(self):
        self.inner.handler = lambda sql, params: [{"registro_id": str(i)} for i in range(6)]

        with mock.patch.object(limits, "max_export_rows", 5):
            with self.assertRaises(HTTPException) as ctx:
                catalogs_routes.export_catalog_records(catalog_id=CAT, format="csv", columns=None, filters=None,
                                                       search=None, current_user=SUPER_ADMIN)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(self.audit[0]["accion"], "QUERY_REJECTED_LIMIT")
        self.assertEqual(self.audit[0]["valor_nuevo"], "ExportTooLarge")

    def test_la_ruta_de_export_usa_filtros_y_busqueda_del_usuario_y_audita_sin_filas(self):
        captured = {}

        def fake_export(catalog_id, search=None, filters=None, column_count=1, field_names=None):
            captured.update(search=search, filters=filters, columns=column_count)
            return [{"registro_id": "r1", "NOMBRE": "Ana", "EDAD": 30}]

        with mock.patch.object(catalog_service, "export_records", fake_export):
            response = catalogs_routes.export_catalog_records(
                catalog_id=CAT, format="csv", columns="NOMBRE,EDAD", search=" ana ",
                filters='[{"field": "EDAD", "min": "18"}]', current_user=SUPER_ADMIN)

        self.assertEqual(captured, {"search": "ana", "filters": [{"field": "EDAD", "min": "18"}], "columns": 2})
        self.assertIn(b"Ana", response.body)
        self.assertEqual(self.audit[-1]["accion"], "EXPORT_RECORDS")
        self.assertEqual(self.audit[-1]["metadata"]["row_count"], 1)
        self.assertNotIn("Ana", str(self.audit[-1]))             # ni filas ni valores de filtros/busqueda


# ---------------------------------------------------------------------------
# 9) Duplicados: solo las claves del archivo, por lotes
# ---------------------------------------------------------------------------
KEY_FIELDS = [
    {"nombre_campo": "VIN", "tipo": "STRING"},
    {"nombre_campo": "CLIENTE", "tipo": "INT64"},
    {"nombre_campo": "NOMBRE", "tipo": "STRING"},
]
KEY_NAMES = ["VIN", "CLIENTE", "NOMBRE"]


def typed_rows(pairs):
    """valid_rows como los arma el import: (fila, [(valor, tipo_bq), ...]) para VIN y CLIENTE."""

    return [(i + 2, [(vin, "STRING"), (client, "INT64"), ("n", "STRING")]) for i, (vin, client) in enumerate(pairs)]


def run_lookup(inner, pairs, key_indexes=(0, 1), fields=None):
    with mock.patch.object(bigquery_service, "client", GovernedClient(inner, "catalog_manager")):
        return import_mod.lookup_existing_keys(
            catalog={"organizacion_id": ORG, "catalogo_id": CAT}, table_ref=REF,
            fields=fields or KEY_FIELDS, field_names=KEY_NAMES, key_indexes=list(key_indexes),
            valid_rows=typed_rows(pairs))


class DuplicateLookup(unittest.TestCase):
    def table_engine(self, table_rows, returned):
        """BigQuery simulado: aplica los `IN UNNEST(@k...)` de la consulta a `table_rows`
        (una secuencia, quiza enorme y perezosa) y cuenta las filas que DEVUELVE."""

        def handler(sql, params):
            self.assertIn("IN UNNEST(", sql)
            checks = []

            if "`VIN`" in sql:
                checks.append(("VIN", params["k0"], "LOWER(TRIM(CAST(`VIN`" in sql))
            if "`CLIENTE`" in sql:
                checks.append(("CLIENTE", params["k1"], False))

            result = []

            for row in table_rows:
                if all((str(row[c]).strip().lower() if lowered else row[c]) in set(values) for c, values, lowered in checks):
                    result.append(row)

            returned.append(len(result))
            return result

        return handler

    def test_no_se_pide_la_tabla_completa_importando_50_filas_a_una_tabla_grande(self):
        returned = []
        big_table = ({"registro_id": f"t{i}", "VIN": f"VIN{i:07}", "CLIENTE": i % 100} for i in range(300_000))
        inner = Inner(self.table_engine(list(big_table), returned))

        file_pairs = [(f"VIN{i * 6000:07}", (i * 6000) % 100) for i in range(50)]
        existing = run_lookup(inner, file_pairs)

        self.assertEqual(len(inner.queries), 1)
        sql, config = inner.last()
        self.assertTrue(sql.startswith("SELECT registro_id, `VIN`, `CLIENTE` FROM `p.d.t` WHERE "))
        self.assertNotIn("SELECT *", sql)                              # solo claves + registro_id
        self.assertIn("LOWER(TRIM(CAST(`VIN` AS STRING))) IN UNNEST(@k0)", sql)
        self.assertIn("`CLIENTE` IN UNNEST(@k1)", sql)

        values = param_values(config)
        self.assertEqual(len(values["k0"]), 50)                       # solo las claves del archivo
        self.assertEqual(len(values["k1"]), len({c for _, c in file_pairs}))
        self.assertLess(sum(returned), 5_000, "no se devuelve el millon: solo candidatas")
        self.assertEqual(len(existing), 50)                            # las 50 existen y se detectan

    def test_la_consulta_lleva_presupuesto_de_duplicados_y_etiquetas(self):
        inner = Inner(lambda sql, params: [])
        run_lookup(inner, [("A", 1)])

        _, config = inner.last()
        self.assertEqual(config.maximum_bytes_billed, limits.bq_duplicate_max_bytes)
        self.assertEqual(config.labels, {"app": "catalog-manager", "cm_protocol": "lk2", "operation": "duplicate-lookup",
                                         "organization": ORG, "catalog": CAT})

    def test_claves_compuestas_no_se_confunden(self):
        returned = []
        table = [
            {"registro_id": "r1", "VIN": "A", "CLIENTE": 1},
            {"registro_id": "r2", "VIN": "B", "CLIENTE": 2},
            {"registro_id": "r3", "VIN": "C", "CLIENTE": 3},
        ]
        inner = Inner(self.table_engine(table, returned))

        # (A,2) y (B,1) NO existen aunque A, B, 1 y 2 existan por separado.
        self.assertEqual(run_lookup(inner, [("A", 2), ("B", 1)]), {})
        self.assertEqual(returned[-1], 2, "el SQL devuelve candidatas (superconjunto)...")

        # ...y el resultado exacto se decide aqui: solo (A,1) y (B,2) coinciden.
        existing = run_lookup(inner, [("A", 1), ("A", 2), ("B", 1), ("B", 2)])
        self.assertEqual(existing, {("a", "1"): "r1", ("b", "2"): "r2"})

    def test_texto_sin_importar_mayusculas_ni_espacios(self):
        inner = Inner(self.table_engine([{"registro_id": "r1", "VIN": "  abc-1 ", "CLIENTE": 1}], []))

        existing = run_lookup(inner, [("ABC-1", 1)])

        self.assertEqual(existing, {("abc-1", "1"): "r1"})
        self.assertEqual(param_values(inner.last()[1])["k0"], ["abc-1"])     # normalizado como key_part

    def test_lotes_2501_claves_con_lote_de_1000_son_3_consultas(self):
        inner = Inner(lambda sql, params: [])
        pairs = [(f"V{i}", i) for i in range(2501)]

        with mock.patch.object(bq_policy, "DUPLICATE_BATCH_SIZE", 1000):
            run_lookup(inner, pairs)

        self.assertEqual(len(inner.queries), 3)
        self.assertEqual([len(param_values(c)["k0"]) for _, c in inner.queries], [1000, 1000, 501])

    def test_claves_repetidas_en_el_archivo_se_consultan_una_sola_vez(self):
        inner = Inner(lambda sql, params: [])

        run_lookup(inner, [("A", 1)] * 3000 + [("B", 2)])

        self.assertEqual(len(inner.queries), 1)
        self.assertEqual(sorted(param_values(inner.last()[1])["k0"]), ["a", "b"])

    def test_claves_vacias_no_se_consultan_y_sin_claves_no_hay_consulta(self):
        inner = Inner(lambda sql, params: [])

        self.assertEqual(run_lookup(inner, []), {})
        self.assertEqual(inner.queries, [])

        rows = [(2, [(None, "STRING"), (1, "INT64"), ("n", "STRING")])]
        with mock.patch.object(bigquery_service, "client", GovernedClient(inner, "catalog_manager")):
            result = import_mod.lookup_existing_keys(
                catalog={}, table_ref=REF, fields=KEY_FIELDS, field_names=KEY_NAMES, key_indexes=[0, 1], valid_rows=rows)

        self.assertEqual(result, {})
        self.assertEqual(inner.queries, [])

    def test_tipos_de_clave_se_envian_tipados(self):
        import datetime

        fields = [{"nombre_campo": "FOLIO", "tipo": "INT64"}, {"nombre_campo": "PRECIO", "tipo": "NUMERIC"},
                  {"nombre_campo": "FECHA", "tipo": "DATE"}, {"nombre_campo": "ACTIVO", "tipo": "BOOL"}]
        names = ["FOLIO", "PRECIO", "FECHA", "ACTIVO"]
        valid_rows = [(2, [(7, "INT64"), (Decimal("1.50"), "NUMERIC"), (datetime.date(2026, 1, 5), "DATE"), (True, "BOOL")])]
        inner = Inner(lambda sql, params: [])

        with mock.patch.object(bigquery_service, "client", GovernedClient(inner, "catalog_manager")):
            import_mod.lookup_existing_keys(catalog={}, table_ref=REF, fields=fields, field_names=names,
                                            key_indexes=[0, 1, 2, 3], valid_rows=valid_rows)

        sql, config = inner.last()
        kinds = {p.name: getattr(p, "array_type", None) for p in config.query_parameters}

        self.assertEqual(kinds, {"k0": "INT64", "k1": "NUMERIC", "k2": "DATE", "k3": "BOOL"})
        self.assertEqual(param_values(config)["k0"], [7])
        self.assertEqual(param_values(config)["k1"], [Decimal("1.50")])
        self.assertNotIn("LOWER(", sql)                                 # solo el texto se normaliza

    def test_un_numero_igual_en_valor_se_detecta_aunque_cambie_el_formato(self):
        fields = [{"nombre_campo": "PRECIO", "tipo": "NUMERIC"}]
        inner = Inner(lambda sql, params: [{"registro_id": "r1", "PRECIO": Decimal("1.5")}])

        with mock.patch.object(bigquery_service, "client", GovernedClient(inner, "catalog_manager")):
            existing = import_mod.lookup_existing_keys(
                catalog={}, table_ref=REF, fields=fields, field_names=["PRECIO"], key_indexes=[0],
                valid_rows=[(2, [(Decimal("1.50"), "NUMERIC")])])

        self.assertEqual(existing, {("1.5",): "r1"})

    def test_las_filas_con_clave_nula_de_la_tabla_se_ignoran(self):
        inner = Inner(lambda sql, params: [{"registro_id": "r1", "VIN": None, "CLIENTE": 1}])

        self.assertEqual(run_lookup(inner, [("A", 1)]), {})

    def test_el_sql_no_contiene_valores_del_archivo(self):
        inner = Inner(lambda sql, params: [])
        run_lookup(inner, [("'; DROP TABLE t; --", 1)])

        sql, config = inner.last()
        self.assertNotIn("DROP", sql)
        self.assertIn("'; drop table t; --", param_values(config)["k0"])


# ---------------------------------------------------------------------------
# 10) Auditoria acotada
# ---------------------------------------------------------------------------
class AuditLimit(unittest.TestCase):
    def test_limit_fuera_de_rango_es_400(self):
        for limit in (0, -1, bq_policy.MAX_AUDIT_LIMIT + 1, 10_000_000):
            with self.assertRaises(HTTPException) as ctx:
                users_routes.get_organization_audit("org", limit=limit)

            self.assertEqual(ctx.exception.status_code, 400)

    def test_limit_valido(self):
        with mock.patch.object(users_routes.audit_service, "list_events", return_value=[]) as listing:
            for limit in (1, 100, bq_policy.MAX_AUDIT_LIMIT):
                users_routes.get_organization_audit("org", limit=limit)

        self.assertEqual(listing.call_count, 3)


if __name__ == "__main__":
    unittest.main()
