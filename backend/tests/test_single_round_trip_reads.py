"""PERF-2: lecturas BigQuery de un solo viaje (`query_and_wait`) tras la bandera BQ_SINGLE_ROUND_TRIP_READS. Sin red: dobles.

    python -m unittest tests.test_single_round_trip_reads -v
"""

import json
import os
import re
import unittest

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery

from app.config import Settings
from app.services import bq_policy
from app.utils import perf

SELECT_SQL = "SELECT registro_id, nombre FROM `proyecto.catalog_manager_dev.catalogos` WHERE catalogo_id = @catalogo_id LIMIT 50"


class FakeRows:
    """Sustituye al RowIterator: filas, total_rows y los datos de la consulta que expone el cliente real."""

    def __init__(self, rows, total_bytes_processed=2048, job_id="job-1"):
        self._rows = list(rows)
        self.total_rows = len(self._rows)
        self.total_bytes_processed = total_bytes_processed
        self.job_id = job_id

    def __iter__(self):
        return iter(self._rows)


class FakeClassicJob:
    def __init__(self, rows, error=None):
        self._rows, self._error = rows, error
        self.result_calls = []

    def result(self, *args, **kwargs):
        self.result_calls.append((args, kwargs))

        if self._error:
            raise self._error

        return FakeRows(self._rows, job_id="classic")


class FakeClient:
    """Cliente con AMBOS caminos: registra cada llamada para comprobar cual se uso."""

    def __init__(self, rows=None, wait_error=None, classic_error=None):
        self.rows = rows if rows is not None else [{"registro_id": "r1"}, {"registro_id": "r2"}]
        self.wait_error, self.classic_error = wait_error, classic_error
        self.query_calls, self.wait_calls, self.classic_jobs = [], [], []

    def query(self, query, job_config=None, **kwargs):
        self.query_calls.append((query, job_config, kwargs))
        job = FakeClassicJob(self.rows, self.classic_error)
        self.classic_jobs.append(job)

        return job

    def query_and_wait(self, query, **kwargs):
        self.wait_calls.append((query, kwargs))

        if self.wait_error:
            raise self.wait_error

        return FakeRows(self.rows)


class ClientWithoutQueryAndWait:
    def __init__(self):
        self.query_calls = []

    def query(self, query, job_config=None, **kwargs):
        self.query_calls.append((query, job_config, kwargs))

        return FakeClassicJob([{"a": 1}])


def governed(client, flag, **extra):
    return bq_policy.GovernedClient(client, metadata_dataset="catalog_manager_dev", single_round_trip_reads=flag, **extra)


def read_config(operation=bq_policy.OP_LIST, parameters=None, organization="org-1", catalog="cat-1", max_bytes=None):
    return bq_policy.build_job_config(operation, query_parameters=parameters, organization_id=organization,
                                      catalog_id=catalog, max_bytes=max_bytes)


class StrictClassifierTests(unittest.TestCase):

    def test_plain_selects_are_single_trip(self):
        for sql in (
            "SELECT 1",
            "select 1",
            "  \n\tSELECT * FROM `p.d.t` WHERE x = @x ORDER BY y LIMIT 10 OFFSET 5",
            "SELECT COUNT(*) AS total FROM `p.d.t`",
            "SELECT a FROM t UNION ALL SELECT a FROM u",
            "(SELECT 1) UNION ALL (SELECT 2)",
            "SELECT AS STRUCT 1 AS a",
            "-- comentario\nSELECT 1",
            "# comentario\nSELECT 1",
            "/* comentario */ SELECT 1",
            "SELECT IF(a > 1, 'x', 'y') FROM t",
            "SELECT * FROM `p.d.t` FOR SYSTEM_TIME AS OF TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)",
        ):
            with self.subTest(sql=sql):
                self.assertTrue(bq_policy.is_strict_single_select(sql))

    def test_legitimate_ctes_are_single_trip(self):
        for sql in (
            "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
            "with x as (select 1 as a) select a from x",
            "WITH x AS (SELECT 1 AS a), y AS (SELECT a FROM x) SELECT * FROM y",
            "WITH x(a) AS (SELECT 1) SELECT a FROM x",
            "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 3) SELECT * FROM r",
            "WITH x AS (\n  SELECT 1 AS a -- comentario\n)\nSELECT a FROM x",
        ):
            with self.subTest(sql=sql):
                self.assertTrue(bq_policy.is_strict_single_select(sql))

    def test_keywords_inside_strings_comments_and_identifiers_do_not_matter(self):
        for sql in (
            "SELECT 'DELETE FROM t; DROP TABLE x' AS texto",
            "SELECT \"a; b\" AS texto",
            "SELECT '''triple; DELETE''' AS texto",
            "SELECT 1 -- ; DELETE FROM t",
            "SELECT 1 /* ; DROP TABLE t */",
            "SELECT `delete` FROM `p.d.drop`",
            "SELECT * FROM t WHERE nombre = 'INSERT' AND otro = 'UPDATE'",
            "SELECT 'it\\'s; fine'",
            "WITH x AS (SELECT 'DELETE' AS a) SELECT a FROM x",
        ):
            with self.subTest(sql=sql):
                self.assertTrue(bq_policy.is_strict_single_select(sql))

    def test_writes_ddl_scripts_and_transactions_are_never_single_trip(self):
        for sql in (
            "INSERT INTO t (a) VALUES (1)",
            "insert into t select 1",
            "UPDATE t SET a = 1 WHERE b = 2",
            "DELETE FROM t WHERE a = 1",
            "MERGE t USING s ON t.a = s.a WHEN MATCHED THEN DELETE",
            "CREATE TABLE t (a INT64)",
            "CREATE OR REPLACE TABLE t AS SELECT 1",
            "CREATE VIEW v AS SELECT 1",
            "DROP TABLE t",
            "ALTER TABLE t ADD COLUMN b INT64",
            "TRUNCATE TABLE t",
            "BEGIN TRANSACTION; INSERT INTO t VALUES (1); COMMIT TRANSACTION;",
            "BEGIN\n  SELECT 1;\nEND",
            "COMMIT",
            "ROLLBACK",
            "DECLARE x INT64 DEFAULT 1; SELECT x",
            "CALL proc()",
            "EXPORT DATA OPTIONS (uri='gs://b/x*.csv', format='CSV') AS SELECT 1",
            "SET x = 1",
            "EXECUTE IMMEDIATE 'SELECT 1'",
            "LOAD DATA INTO t FROM FILES (format='CSV', uris=['gs://b/x'])",
            "GRANT `roles/viewer` ON TABLE t TO 'user:a@b.c'",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(bq_policy.is_strict_single_select(sql))

    def test_multi_statement_and_trailing_script_are_never_single_trip(self):
        for sql in (
            "SELECT 1; SELECT 2",
            "SELECT 1; DELETE FROM t",
            "SELECT 1;",
            "SELECT 1 ; ",
            "-- inicio\nSELECT 1;\nDROP TABLE t",
            "/* a */ SELECT 1; /* b */ INSERT INTO t VALUES (1)",
            "WITH x AS (SELECT 1) SELECT * FROM x; DELETE FROM t",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(bq_policy.is_strict_single_select(sql))

    def test_comment_followed_by_script_is_not_single_trip(self):
        for sql in (
            "-- SELECT 1\nDELETE FROM t",
            "/* SELECT 1 */ UPDATE t SET a = 1",
            "# SELECT 1\nINSERT INTO t VALUES (1)",
            "-- SELECT 1\nBEGIN TRANSACTION; DELETE FROM t; COMMIT TRANSACTION;",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(bq_policy.is_strict_single_select(sql))

    def test_cte_followed_by_non_select_is_not_single_trip(self):
        for sql in (
            "WITH x AS (SELECT 1) DELETE FROM t WHERE a IN (SELECT * FROM x)",
            "WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x",
            "WITH x AS (SELECT 1) UPDATE t SET a = 1 WHERE TRUE",
            "WITH x AS (SELECT 1) MERGE t USING x ON TRUE WHEN MATCHED THEN DELETE",
            "WITH x AS (SELECT 1)",
            "WITH",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(bq_policy.is_strict_single_select(sql))

    def test_whitespace_and_case_do_not_break_the_exclusions(self):
        for sql in ("\n\n  dElEtE   FROM t", "\t\tInSeRt\nINTO t VALUES (1)", "  \r\n BEGIN\r\n TRANSACTION;"):
            with self.subTest(sql=sql):
                self.assertFalse(bq_policy.is_strict_single_select(sql))

    def test_ambiguous_inputs_fall_back_to_the_current_path(self):
        for sql in (
            "SELECT 'sin cerrar",
            "SELECT \"sin cerrar",
            "SELECT '''sin cerrar",
            "SELECT `sin cerrar",
            "SELECT 1 /* sin cerrar",
            "SELECT r'raw\\' ; DELETE FROM t'",
            "SELECT b'bytes'",
            "SELECT rb'x'",
            "SELECT 'a\nb'",
            "",
            "   ",
            "--solo comentario",
            "1",
            None,
            b"SELECT 1",
            123,
        ):
            with self.subTest(sql=sql):
                self.assertFalse(bq_policy.is_strict_single_select(sql))

    def test_statement_kind_is_not_the_criterion(self):
        # statement_kind() clasifica como "read" estas sentencias: la clasificacion estricta NO.
        for sql in ("BEGIN TRANSACTION", "DECLARE x INT64", "CALL p()", "EXPORT DATA OPTIONS(uri='x') AS SELECT 1"):
            with self.subTest(sql=sql):
                self.assertEqual(bq_policy.statement_kind(sql), "read")
                self.assertFalse(bq_policy.is_strict_single_select(sql))


class FlagOffTests(unittest.TestCase):

    def test_flag_is_off_by_default_everywhere(self):
        self.assertIs(Settings.model_fields["bq_single_round_trip_reads"].default, False)
        client = FakeClient()
        default_governed = bq_policy.GovernedClient(client, metadata_dataset="catalog_manager_dev")

        job = default_governed.query(SELECT_SQL, job_config=read_config())
        job.result()

        self.assertEqual(len(client.query_calls), 1)
        self.assertEqual(client.wait_calls, [])

    def test_flag_off_uses_the_current_path_exactly(self):
        client = FakeClient()
        job = governed(client, False).query(SELECT_SQL, job_config=read_config())

        self.assertIsInstance(job, bq_policy.GovernedJob)
        rows = list(job.result())

        self.assertEqual(rows, [{"registro_id": "r1"}, {"registro_id": "r2"}])
        self.assertEqual(len(client.query_calls), 1)
        self.assertEqual(client.wait_calls, [])
        self.assertEqual(client.classic_jobs[0].result_calls, [((), {})])

    def test_flag_off_keeps_errors_and_budget_translation(self):
        budget = google_exceptions.BadRequest("Query exceeded limit for bytes billed")
        client = FakeClient(classic_error=budget)

        with self.assertRaises(bq_policy.QueryBudgetExceeded):
            governed(client, False).query(SELECT_SQL).result()

        not_found = google_exceptions.NotFound("tabla")

        with self.assertRaises(google_exceptions.NotFound):
            governed(FakeClient(classic_error=not_found), False).query(SELECT_SQL).result()

    def test_flag_off_never_calls_query_and_wait_even_for_selects(self):
        client = FakeClient()
        governed(client, False).query("SELECT 1").result()
        governed(client, False).query("WITH x AS (SELECT 1) SELECT * FROM x").result()

        self.assertEqual(client.wait_calls, [])
        self.assertEqual(len(client.query_calls), 2)


class FlagOnTests(unittest.TestCase):

    def test_select_uses_a_single_round_trip(self):
        client = FakeClient()
        job = governed(client, True).query(SELECT_SQL, job_config=read_config())

        self.assertIsInstance(job, bq_policy.GovernedSingleTripJob)
        self.assertEqual(client.wait_calls, [], "query() no debe salir a la red: la consulta corre en result()")

        rows = list(job.result())

        self.assertEqual(rows, [{"registro_id": "r1"}, {"registro_id": "r2"}])
        self.assertEqual(client.query_calls, [])
        self.assertEqual(len(client.wait_calls), 1)

    def test_with_select_uses_a_single_round_trip(self):
        client = FakeClient()
        governed(client, True).query("WITH x AS (SELECT 1 AS a) SELECT a FROM x", job_config=read_config()).result()

        self.assertEqual(len(client.wait_calls), 1)
        self.assertEqual(client.query_calls, [])

    def test_same_sql_labels_budget_parameters_and_defaults_are_preserved(self):
        client = FakeClient()
        parameters = [bigquery.ScalarQueryParameter("catalogo_id", "STRING", "cat-1")]
        config = read_config(parameters=parameters, max_bytes=123456)
        governed(client, True, base_labels={"application": "catalog-manager", "environment": "development"}).query(
            SELECT_SQL, job_config=config).result()

        sql, kwargs = client.wait_calls[0]

        self.assertEqual(sql, SELECT_SQL)
        # Solo job_config: retry, job_retry, timeout, api_timeout y wait_timeout quedan por omision (los mismos que query()).
        self.assertEqual(set(kwargs), {"job_config"})
        sent = kwargs["job_config"]
        self.assertEqual(sent.maximum_bytes_billed, 123456)
        self.assertEqual(sent.labels["app"], "catalog-manager")
        self.assertEqual(sent.labels["operation"], "list-records")
        self.assertEqual(sent.labels["organization"], "org-1")
        self.assertEqual(sent.labels["catalog"], "cat-1")
        self.assertEqual(sent.labels["application"], "catalog-manager")
        self.assertEqual(sent.labels["environment"], "development")
        self.assertEqual([(p.name, p.value) for p in sent.query_parameters], [("catalogo_id", "cat-1")])

    def test_labels_and_budget_are_identical_to_the_classic_path(self):
        parameters = [bigquery.ScalarQueryParameter("catalogo_id", "STRING", "cat-1")]
        base = {"application": "catalog-manager", "environment": "development"}
        classic_client, single_client = FakeClient(), FakeClient()

        governed(classic_client, False, base_labels=base).query(SELECT_SQL, job_config=read_config(parameters=parameters)).result()
        governed(single_client, True, base_labels=base).query(SELECT_SQL, job_config=read_config(parameters=parameters)).result()

        classic = classic_client.query_calls[0][1]
        single = single_client.wait_calls[0][1]["job_config"]

        self.assertEqual(classic.labels, single.labels)
        self.assertEqual(classic.maximum_bytes_billed, single.maximum_bytes_billed)
        self.assertEqual(classic.to_api_repr(), single.to_api_repr())

    def test_default_budget_is_applied_when_the_caller_sets_none(self):
        client = FakeClient()
        governed(client, True).query("SELECT 1").result()
        governed(client, True).query("SELECT * FROM `p.catalog_manager_dev.catalogos`").result()

        plain = client.wait_calls[0][1]["job_config"]
        metadata = client.wait_calls[1][1]["job_config"]

        self.assertEqual(plain.maximum_bytes_billed, bq_policy.limits.bq_list_max_bytes)
        self.assertEqual(metadata.maximum_bytes_billed, bq_policy.limits.bq_metadata_max_bytes)
        self.assertEqual(metadata.labels["operation"], "metadata-read")

    def test_location_and_project_are_forwarded(self):
        client = FakeClient()
        governed(client, True).query("SELECT 1", location="US", project="proyecto").result()

        self.assertEqual(client.wait_calls[0][1]["location"], "US")
        self.assertEqual(client.wait_calls[0][1]["project"], "proyecto")
        self.assertEqual(client.query_calls, [])

    def test_unknown_query_arguments_use_the_current_path(self):
        client = FakeClient()
        governed(client, True).query("SELECT 1", job_id="mi-job").result()
        governed(client, True).query("SELECT 1", timeout=5).result()

        self.assertEqual(client.wait_calls, [])
        self.assertEqual(len(client.query_calls), 2)

    def test_result_with_arguments_uses_the_current_path(self):
        client = FakeClient()
        rows = governed(client, True).query("SELECT 1").result(timeout=3)

        self.assertEqual(client.wait_calls, [])
        self.assertEqual(len(client.query_calls), 1)
        self.assertEqual(client.classic_jobs[0].result_calls, [((), {"timeout": 3})])
        self.assertEqual(list(rows), client.rows)

    def test_client_without_query_and_wait_uses_the_current_path(self):
        client = ClientWithoutQueryAndWait()
        rows = list(governed(client, True).query("SELECT 1").result())

        self.assertEqual(rows, [{"a": 1}])
        self.assertEqual(len(client.query_calls), 1)

    def test_result_exposes_what_select_callers_use(self):
        client = FakeClient()
        rows = governed(client, True).query("SELECT 1").result()

        self.assertEqual(rows.total_rows, 2)
        self.assertEqual(rows.total_bytes_processed, 2048)
        self.assertEqual([dict(r) for r in rows], client.rows)

    def test_job_attributes_of_other_statements_are_not_available_on_reads(self):
        job = governed(FakeClient(), True).query("SELECT 1")

        with self.assertRaises(AttributeError):
            job.num_dml_affected_rows

    def test_sql_guard_still_runs_first_and_blocks(self):
        client = FakeClient()
        seen = []

        def guard(sql):
            seen.append(sql)
            raise PermissionError("entorno ajeno")

        with self.assertRaises(PermissionError):
            governed(client, True, sql_guard=guard).query(SELECT_SQL)

        self.assertEqual(seen, [SELECT_SQL])
        self.assertEqual(client.wait_calls, [])
        self.assertEqual(client.query_calls, [])


class FlagOnExclusionTests(unittest.TestCase):
    """Con la bandera ENCENDIDA estas sentencias salen por el camino actual: client.query() y nunca query_and_wait()."""

    STATEMENTS = (
        "INSERT INTO `p.d.t` (a) VALUES (1)",
        "UPDATE `p.d.t` SET a = 1 WHERE b = 2",
        "DELETE FROM `p.d.t` WHERE a = 1",
        "MERGE `p.d.t` T USING `p.d.s` S ON T.a = S.a WHEN MATCHED THEN DELETE",
        "CREATE TABLE `p.d.t` (a INT64)",
        "CREATE OR REPLACE TABLE `p.d.t` AS SELECT 1",
        "DROP TABLE `p.d.t`",
        "ALTER TABLE `p.d.t` ADD COLUMN b INT64",
        "TRUNCATE TABLE `p.d.t`",
        "BEGIN TRANSACTION; INSERT INTO `p.d.t` VALUES (1); COMMIT TRANSACTION;",
        "COMMIT",
        "ROLLBACK",
        "DECLARE x INT64 DEFAULT 1; SELECT x",
        "CALL `p.d.proc`()",
        "EXPORT DATA OPTIONS (uri='gs://b/x*.csv', format='CSV') AS SELECT 1",
        "SELECT 1; SELECT 2",
        "SELECT 1; DELETE FROM `p.d.t`",
        "-- SELECT 1\nDELETE FROM `p.d.t`",
        "WITH x AS (SELECT 1) DELETE FROM `p.d.t` WHERE a IN (SELECT * FROM x)",
        "\n  dElEtE FROM `p.d.t`",
    )

    def test_exclusions_never_use_the_single_trip_path(self):
        for sql in self.STATEMENTS:
            with self.subTest(sql=sql):
                client = FakeClient()
                job = governed(client, True).query(sql)

                self.assertIsInstance(job, bq_policy.GovernedJob)
                job.result()
                self.assertEqual(client.wait_calls, [])
                self.assertEqual(len(client.query_calls), 1)

    def test_dml_keeps_its_budget_labels_and_job_attributes(self):
        class DmlJob:
            num_dml_affected_rows = 3

            def result(self, *a, **k):
                return []

        class DmlClient:
            def __init__(self):
                self.configs = []

            def query(self, query, job_config=None, **kwargs):
                self.configs.append(job_config)
                return DmlJob()

            def query_and_wait(self, *a, **k):
                raise AssertionError("un DML no puede usar query_and_wait")

        client = DmlClient()
        job = governed(client, True).query("DELETE FROM `p.d.t` WHERE a = 1")
        job.result()

        self.assertEqual(job.num_dml_affected_rows, 3)
        self.assertEqual(client.configs[0].maximum_bytes_billed, bq_policy.limits.bq_dml_max_bytes)
        self.assertEqual(client.configs[0].labels["operation"], "dml")

    def test_non_query_api_calls_are_unchanged(self):
        class ApiClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.calls = []

            def get_table(self, table, *a, **k):
                self.calls.append(("get_table", table))
                return "tabla"

            def delete_table(self, table, *a, **k):
                self.calls.append(("delete_table", table))

        client = ApiClient()
        gov = governed(client, True)

        self.assertEqual(gov.get_table("p.d.t"), "tabla")
        gov.delete_table("p.d.t")
        self.assertEqual(client.calls, [("get_table", "p.d.t"), ("delete_table", "p.d.t")])
        self.assertEqual(client.wait_calls, [])

        with self.assertRaises(PermissionError):
            gov.list_datasets()


class ErrorTranslationTests(unittest.TestCase):

    def test_budget_exceeded_is_translated_like_the_current_path(self):
        error = google_exceptions.BadRequest("Query exceeded limit for bytes billed: 1000. 5000 or higher required.")
        client = FakeClient(wait_error=error)

        with self.assertRaises(bq_policy.QueryBudgetExceeded) as raised:
            governed(client, True).query(SELECT_SQL, job_config=read_config()).result()

        self.assertEqual(raised.exception.status_code, 422)
        self.assertEqual(raised.exception.detail, bq_policy.MSG_BUDGET_EXCEEDED)
        self.assertNotIn("5000", str(raised.exception.detail))

    def test_budget_exceeded_by_reason_is_translated(self):
        error = google_exceptions.Forbidden("no")
        error._errors = [{"reason": "bytesBilledLimitExceeded", "message": "no"}]

        with self.assertRaises(bq_policy.QueryBudgetExceeded):
            governed(FakeClient(wait_error=error), True).query("SELECT 1").result()

    def test_same_exception_types_as_the_current_path(self):
        for error in (
            google_exceptions.NotFound("tabla no existe"),
            google_exceptions.BadRequest("Unrecognized name: x"),
            google_exceptions.Forbidden("sin permiso"),
            google_exceptions.ServiceUnavailable("transitorio"),
            google_exceptions.InternalServerError("interno"),
        ):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(type(error)) as single:
                    governed(FakeClient(wait_error=error), True).query("SELECT 1").result()

                with self.assertRaises(type(error)) as classic:
                    governed(FakeClient(classic_error=error), False).query("SELECT 1").result()

                self.assertIs(single.exception, error)
                self.assertIs(classic.exception, error)

    def test_non_google_errors_propagate_untouched(self):
        error = RuntimeError("fallo inesperado")

        with self.assertRaises(RuntimeError) as raised:
            governed(FakeClient(wait_error=error), True).query("SELECT 1").result()

        self.assertIs(raised.exception, error)

    def test_a_failed_read_can_be_repeated_after_the_failure(self):
        client = FakeClient(wait_error=google_exceptions.ServiceUnavailable("transitorio"))
        job = governed(client, True).query("SELECT 1")

        with self.assertRaises(google_exceptions.ServiceUnavailable):
            job.result()

        client.wait_error = None

        self.assertEqual(len(list(job.result())), 2)
        self.assertEqual(len(client.wait_calls), 2)


class ObservabilityTests(unittest.TestCase):

    def run_in_request(self, fn):
        timing, token = perf.begin()

        try:
            fn()
            return timing.summary(100.0)
        finally:
            perf.end(token)

    def test_single_trip_feeds_request_timing_with_one_query(self):
        client = FakeClient()
        summary = self.run_in_request(lambda: list(governed(client, True).query(SELECT_SQL, job_config=read_config()).result()))
        operation = summary["operations"][0]

        self.assertEqual(summary["bigquery_queries"], 1, "ninguna consulta extra por medir")
        self.assertEqual(summary["bigquery_errors"], 0)
        self.assertEqual(summary["bigquery_bytes_processed"], 2048)
        self.assertEqual(operation["path"], "single_trip")
        self.assertEqual(operation["bytes_processed"], 2048)
        self.assertTrue(operation["ok"])
        self.assertIn("shape", operation)
        self.assertIn("exact", operation)
        self.assertEqual(operation["name"], "list-records")

    def test_cache_hit_and_server_time_are_documented_losses(self):
        client = FakeClient()
        summary = self.run_in_request(lambda: governed(client, True).query("SELECT 1").result())
        operation = summary["operations"][0]

        self.assertNotIn("cache_hit", operation)
        self.assertNotIn("bq_server_ms", operation)
        self.assertEqual(summary["bigquery_cache_hits"], 0)
        # No se pidio nada mas al cliente para recuperarlos (sin get_job ni segundas llamadas).
        self.assertEqual(len(client.wait_calls), 1)
        self.assertEqual(client.query_calls, [])

    def test_error_is_counted_once(self):
        client = FakeClient(wait_error=google_exceptions.NotFound("x"))

        def run():
            with self.assertRaises(google_exceptions.NotFound):
                governed(client, True).query("SELECT 1").result()

        summary = self.run_in_request(run)

        self.assertEqual(summary["bigquery_errors"], 1)
        self.assertFalse(summary["operations"][0]["ok"])

    def test_no_sql_or_parameter_values_in_the_timing_record(self):
        secret = "SELECT secreto FROM `p.catalog_manager_dev.usuarios` WHERE email = 'ana@example.com'"
        parameters = [bigquery.ScalarQueryParameter("email", "STRING", "ana@example.com")]
        summary = self.run_in_request(
            lambda: governed(FakeClient(), True).query(secret, job_config=read_config(parameters=parameters)).result())
        dumped = json.dumps(summary)

        self.assertNotIn("ana@example.com", dumped)
        self.assertNotIn("secreto", dumped)
        self.assertNotIn("SELECT", dumped)

    def test_a_failure_inside_the_measurement_never_breaks_the_query(self):
        class BrokenRows(FakeRows):
            @property
            def total_bytes_processed(self):
                raise RuntimeError("medicion rota")

            @total_bytes_processed.setter
            def total_bytes_processed(self, value):
                pass

        class Client(FakeClient):
            def query_and_wait(self, query, **kwargs):
                super().query_and_wait(query, **kwargs)
                return BrokenRows([{"a": 1}])

        rows = list(governed(Client(), True).query("SELECT 1").result())

        self.assertEqual(rows, [{"a": 1}])

    def test_outside_a_request_it_returns_the_real_iterator(self):
        rows = governed(FakeClient(), True).query("SELECT 1").result()

        self.assertIsInstance(rows, FakeRows)

    def test_flag_off_measurement_is_unchanged(self):
        class Job:
            total_bytes_processed = 10
            cache_hit = True

            def result(self, *a, **k):
                return []

        class Client:
            def query(self, query, job_config=None, **kwargs):
                return Job()

        summary = self.run_in_request(lambda: governed(Client(), False).query("SELECT 1").result())
        operation = summary["operations"][0]

        self.assertNotIn("path", operation)
        self.assertEqual(operation["bytes_processed"], 10)
        self.assertEqual(summary["bigquery_cache_hits"], 1)


class SourceGuardTests(unittest.TestCase):

    def test_no_script_or_write_path_calls_query_and_wait(self):
        import inspect

        source = inspect.getsource(bq_policy)

        self.assertEqual(len(re.findall(r"\.query_and_wait\(", source)), 1, "query_and_wait solo se llama desde GovernedSingleTripJob")

    def test_application_code_does_not_call_query_and_wait_directly(self):
        import pathlib

        offenders = []

        for path in pathlib.Path(__file__).resolve().parents[1].joinpath("app").rglob("*.py"):
            if path.name == "bq_policy.py":
                continue

            if re.search(r"\.query_and_wait\(", path.read_text(encoding="utf-8")):
                offenders.append(path.name)

        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
