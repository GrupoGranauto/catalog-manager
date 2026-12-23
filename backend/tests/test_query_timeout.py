"""F18: tope de tiempo opcional de las lecturas (BQ_READ_JOB_TIMEOUT_SECONDS).

    python -m unittest discover -s tests -p "test_query_timeout.py" -v
"""

import inspect
import unittest
from unittest import mock
from unittest.mock import patch

from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery
from google.cloud.bigquery import _job_helpers
from google.cloud.bigquery.retry import DEFAULT_JOB_RETRY, DEFAULT_RETRY

from app.routes import health
from app.services import bq_policy


class Job:
    def __init__(self, error=None):
        self.error = error

    def result(self, *args, **kwargs):
        if self.error:
            raise self.error

        return []


class Client:
    def __init__(self, error=None):
        self.error = error
        self.configs = []

    def query(self, query, job_config=None, **kwargs):
        self.configs.append(job_config)

        return Job(self.error)


def run(query: str, seconds: int, error=None):
    client = Client(error)

    with patch.object(bq_policy.limits, "bq_read_job_timeout_seconds", seconds):
        bq_policy.GovernedClient(client, "meta").query(query).result()

    return client.configs[0]


class ReadTimeout(unittest.TestCase):
    def test_apagado_no_pone_tope(self):
        self.assertIsNone(run("SELECT 1", 0).job_timeout_ms)

    def test_encendido_pone_tope_a_una_lectura(self):
        self.assertEqual(int(run("SELECT 1", 30).job_timeout_ms), 30_000)

    def test_nunca_en_escrituras_ni_scripts(self):
        for query in ("UPDATE t SET a = 1 WHERE TRUE", "INSERT INTO t (a) VALUES (1)", "BEGIN TRANSACTION; COMMIT TRANSACTION;",
                      "CREATE TABLE t (a INT64)", "DECLARE x INT64; SELECT x"):
            with self.subTest(query=query):
                self.assertIsNone(run(query, 30).job_timeout_ms)

    def test_ni_con_job_id_propio_ni_con_tabla_destino(self):
        client = Client()

        with patch.object(bq_policy.limits, "bq_read_job_timeout_seconds", 30):
            governed = bq_policy.GovernedClient(client, "meta")
            governed.query("SELECT 1", job_id="propio").result()
            governed.query("SELECT 1", job_config=bigquery.QueryJobConfig(destination="p.d.t")).result()

        self.assertEqual([config.job_timeout_ms for config in client.configs], [None, None])

    def test_el_corte_es_504(self):
        with self.assertRaises(bq_policy.QueryTimedOut) as raised:
            run("SELECT 1", 30, google_exceptions.BadRequest("Job timed out after 30 sec"))

        self.assertEqual(raised.exception.status_code, 504)

    def test_apagado_el_error_no_se_traduce(self):
        with self.assertRaises(google_exceptions.BadRequest):
            run("SELECT 1", 0, google_exceptions.BadRequest("Job timed out"))


class RealLibrary(unittest.TestCase):
    """Funciones REALES de google-cloud-bigquery sobre un doble (la suite prohibe el cliente real): el corte es 504 y el trabajo no se vuelve a enviar."""

    MESSAGE = "Job execution was cancelled: Job timed out after 30s"

    def run_cancelled(self, single_trip: bool):
        client = mock.Mock(project="p", default_query_job_config=None, location="US")
        client._default_query_job_config = None
        sent = []

        def call_api(retry, span_name=None, span_attributes=None, job_ref=None, headers=None, **request):
            method, path = request.get("method"), request["path"]
            body = request.get("data") or {}
            sent.append((method, path.rsplit("/", 1)[0].rsplit("/", 1)[-1], path.rsplit("/", 1)[-1], body))
            error = {"reason": "stopped", "message": self.MESSAGE}
            reference = {"projectId": "p", "jobId": "j1", "location": "US"}
            job = {"jobReference": reference, "configuration": {"query": {"query": "SELECT 1"}}, "status": {"state": "DONE", "errorResult": error, "errors": [error]}}

            if method == "POST" and path.endswith("/queries"):
                raise google_exceptions.BadRequest(self.MESSAGE, errors=[error])

            if method == "GET" and "/queries/" in path:
                raise google_exceptions.BadRequest(self.MESSAGE, errors=[error])

            return job

        def query(sql, job_config=None, **_):
            return _job_helpers.query_jobs_insert(client, sql, job_config, None, None, "US", "p", DEFAULT_RETRY, None, DEFAULT_JOB_RETRY)

        def query_and_wait(sql, job_config=None, **_):
            return _job_helpers.query_and_wait(client, sql, job_config=job_config, location="US", project="p", api_timeout=None, wait_timeout=None,
                                               retry=DEFAULT_RETRY, job_retry=DEFAULT_JOB_RETRY)

        client._call_api, client.query, client.query_and_wait = call_api, query, query_and_wait
        client._get_query_results.side_effect = google_exceptions.BadRequest(self.MESSAGE, errors=[{"reason": "stopped", "message": self.MESSAGE}])

        with patch.object(bq_policy.limits, "bq_read_job_timeout_seconds", 30), self.assertRaises(bq_policy.QueryTimedOut):
            bq_policy.GovernedClient(client, "meta", single_round_trip_reads=single_trip).query("SELECT 1").result()

        return [call for call in sent if call[0] == "POST"]

    def test_camino_de_dos_viajes(self):
        posts = self.run_cancelled(False)

        self.assertEqual(len(posts), 1)
        self.assertEqual(int(posts[0][3]["configuration"]["jobTimeoutMs"]), 30_000)

    def test_camino_de_un_viaje(self):
        posts = self.run_cancelled(True)

        self.assertEqual(len(posts), 1)
        self.assertEqual(int(posts[0][3]["jobTimeoutMs"]), 30_000)


class Health(unittest.TestCase):
    def test_health_no_usa_hilos_ni_bigquery(self):
        self.assertTrue(inspect.iscoroutinefunction(health.health_check))
        self.assertNotIn("bigquery", inspect.getsource(health))


if __name__ == "__main__":
    unittest.main()
