"""PERF-1: instrumentacion de latencia (solo medicion). Sin red ni BigQuery: dobles.

    python -m unittest tests.test_perf_timing -v
"""

import asyncio
import json
import logging
import os
import time
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from fastapi import FastAPI, HTTPException

from app.services import bq_policy
from app.utils import perf
from app.utils.error_handling import REQUEST_ID_HEADER, RequestIdMiddleware, UnhandledErrorMiddleware
from app.utils.timing_middleware import TimingMiddleware

class Response:
    def __init__(self, status_code, headers, body):
        self.status_code = status_code
        self.headers = {k.decode().lower(): v.decode() for k, v in headers}
        self.body = body

    def json(self):
        return json.loads(self.body)


def asgi_get(app, path, headers=None):
    """GET directo contra la app ASGI (sin httpx)."""

    raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "headers": raw_headers,
             "client": ("127.0.0.1", 1234), "server": ("test", 80)}
    sent = []

    async def run():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await app(scope, receive, send)

    asyncio.run(run())

    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")

    return Response(start["status"], start["headers"], body)


ORIGIN = "http://localhost:3000"
SECRET_SQL = "SELECT secreto FROM `proyecto.catalog_manager_dev.usuarios` WHERE email = 'ana@example.com'"


class FakeJob:
    def __init__(self, delay=0.0, error=None, bytes_processed=1234, cache_hit=False):
        self.delay, self.error = delay, error
        self.total_bytes_processed = bytes_processed
        self.cache_hit = cache_hit
        now = datetime.now(timezone.utc)
        self.started, self.ended = now, now + timedelta(milliseconds=7)

    def result(self, *a, **k):
        time.sleep(self.delay)

        if self.error:
            raise self.error

        return []


class FakeClient:
    def __init__(self, job_factory=FakeJob):
        self.job_factory = job_factory

    def query(self, query, job_config=None, **kwargs):
        return self.job_factory()

    def get_table(self, table, *a, **k):
        time.sleep(0.005)
        return object()


def governed(job_factory=FakeJob):
    return bq_policy.GovernedClient(FakeClient(job_factory), metadata_dataset="catalog_manager_dev")


def build_app(**middleware):
    app = FastAPI()

    @app.get("/items/{item_id}")
    def item(item_id: str):
        client = governed()
        client.query(SECRET_SQL).result()
        client.query(SECRET_SQL).result()

        with perf.span(perf.CAT_STORAGE, "ftp_connect"):
            time.sleep(0.01)

        return {"id": item_id}

    @app.get("/denied")
    def denied():
        raise HTTPException(status_code=403, detail="no")

    @app.get("/boom")
    def boom():
        governed(lambda: FakeJob(error=RuntimeError("fallo interno"))).query("SELECT 1").result()

    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(TimingMiddleware, **middleware)
    app.add_middleware(RequestIdMiddleware)

    return app


def timing_logs(captured):
    return [json.loads(r.getMessage()) for r in captured.records if r.name == "app.perf"]


class RequestTimingTests(unittest.TestCase):

    def call(self, path="/items/id-real-zzq", headers=None, **middleware):
        with self.assertLogs("app.perf", level=logging.INFO) as captured:
            response = asgi_get(build_app(**middleware), path, headers)

        return response, timing_logs(captured)[-1]

    def test_request_timing_event_has_expected_fields(self):
        response, record = self.call()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(record["event"], "request_timing")
        self.assertEqual(record["method"], "GET")
        self.assertEqual(record["path"], "/items/{item_id}")      # plantilla, no el id real
        self.assertEqual(record["status"], 200)
        self.assertEqual(record["request_id"], response.headers[REQUEST_ID_HEADER.lower()])
        self.assertEqual(record["bigquery_queries"], 2)
        self.assertEqual(record["bigquery_repeated_queries"], 1)
        self.assertGreater(record["storage_ms"], 5)
        self.assertGreaterEqual(record["duration_ms"], record["storage_ms"])
        self.assertEqual(record["bigquery_bytes_processed"], 2468)

    def test_no_secrets_or_sql_in_logs_or_headers(self):
        response, record = self.call(
            headers={"Authorization": "Bearer TOKEN-SECRETO", "Cookie": "sid=COOKIE-SECRETA", "Origin": ORIGIN},
            server_timing=True, log_operations=True, allowed_origins=[ORIGIN],
        )
        dump = json.dumps(record) + str(dict(response.headers))

        for forbidden in ("TOKEN-SECRETO", "COOKIE-SECRETA", "ana@example.com", "SELECT", "usuarios", "catalog_manager_dev", "id-real-zzq"):
            self.assertNotIn(forbidden, dump)

    def test_server_timing_disabled_by_default(self):
        response, _ = self.call()

        self.assertNotIn("server-timing", response.headers)

    def test_server_timing_and_timing_allow_origin(self):
        response, _ = self.call(headers={"Origin": ORIGIN}, server_timing=True, allowed_origins=[ORIGIN])
        header = response.headers["server-timing"]

        for metric in ("total;dur=", "auth;dur=", "bq;dur=", "storage;dur=", "app;dur=", 'bqn;desc="2"'):
            self.assertIn(metric, header)

        self.assertEqual(response.headers["timing-allow-origin"], ORIGIN)

    def test_timing_allow_origin_not_sent_to_foreign_origin(self):
        response, _ = self.call(headers={"Origin": "https://evil.example"}, server_timing=True, allowed_origins=[ORIGIN])

        self.assertNotIn("timing-allow-origin", response.headers)

    def test_4xx_is_measured_and_unchanged(self):
        response, record = self.call("/denied")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "no"})
        self.assertEqual(record["status"], 403)

    def test_5xx_error_path_counts_bigquery_error(self):
        response, record = self.call("/boom")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(record["status"], 500)
        self.assertEqual(record["bigquery_errors"], 1)

    def test_unmatched_route_uses_generic_path(self):
        response, record = self.call("/no-existe-123")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(record["path"], "unmatched")

    def test_disabled_middleware_is_transparent(self):
        response = asgi_get(build_app(enabled=False), "/items/x")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "x"})
        self.assertNotIn("server-timing", response.headers)

    def test_response_body_and_status_unchanged_when_enabled(self):
        enabled = asgi_get(build_app(server_timing=True), "/items/x")
        disabled = asgi_get(build_app(enabled=False), "/items/x")

        self.assertEqual((enabled.status_code, enabled.json()), (disabled.status_code, disabled.json()))

    def test_operations_detail_is_opt_in(self):
        _, quiet = self.call()
        _, verbose = self.call(log_operations=True)

        self.assertNotIn("operations", quiet)
        names = [op["name"] for op in verbose["operations"]]
        self.assertIn("ftp_connect", names)
        self.assertEqual(sum(1 for op in verbose["operations"] if op["category"] == "bigquery"), 2)

    def test_sync_route_in_threadpool_shares_context(self):
        # Las rutas `def` corren en el threadpool: el acumulador debe verse desde alli.
        response = asgi_get(build_app(server_timing=True), "/items/x")

        self.assertIn('bqn;desc="2"', response.headers.get("server-timing", ""))


class BigQueryTimingTests(unittest.TestCase):

    def test_query_timing_records_submit_wait_and_job_stats(self):
        timing, token = perf.begin()

        try:
            governed(lambda: FakeJob(delay=0.02)).query(SECRET_SQL).result()
            summary = timing.summary(100.0)
        finally:
            perf.end(token)

        operation = summary["operations"][0]
        self.assertEqual(summary["bigquery_queries"], 1)
        self.assertGreaterEqual(operation["wait_ms"], 15)
        self.assertEqual(operation["bytes_processed"], 1234)
        self.assertEqual(operation["bq_server_ms"], 7.0)
        self.assertEqual(operation["target"], "metadata")
        self.assertNotIn("ana@example.com", json.dumps(operation))
        self.assertNotIn("SELECT", json.dumps(operation))

    def test_get_table_counts_as_bigquery_call(self):
        timing, token = perf.begin()

        try:
            governed().get_table("proyecto.dataset.tabla")
            summary = timing.summary(50.0)
        finally:
            perf.end(token)

        self.assertEqual(summary["bigquery_queries"], 1)
        self.assertGreaterEqual(summary["bigquery_ms"], 4)

    def test_budget_error_is_still_translated(self):
        from google.api_core import exceptions as google_exceptions

        error = google_exceptions.BadRequest("Query exceeded limit for bytes billed")
        timing, token = perf.begin()

        try:
            with self.assertRaises(bq_policy.QueryBudgetExceeded):
                governed(lambda: FakeJob(error=error)).query("SELECT 1").result()
        finally:
            perf.end(token)

    def test_row_fetch_time_is_measured_and_rows_are_unchanged(self):
        class SlowRows:
            total_rows = 3

            def __iter__(self):
                time.sleep(0.02)          # primera pagina: ida y vuelta de red
                yield from ({"a": 1}, {"a": 2}, {"a": 3})

        class RowsJob(FakeJob):
            def result(self, *a, **k):
                return SlowRows()

        timing, token = perf.begin()

        try:
            rows = governed(RowsJob).query("SELECT 1").result()
            data = list(rows)
            total = rows.total_rows
            summary = timing.summary(100.0)
        finally:
            perf.end(token)

        self.assertEqual(data, [{"a": 1}, {"a": 2}, {"a": 3}])
        self.assertEqual(total, 3)
        self.assertGreaterEqual(summary["operations"][0]["rows_ms"], 15)
        self.assertGreaterEqual(summary["bigquery_ms"], 15)

    def test_a_failure_inside_the_measurement_never_breaks_the_query(self):
        from unittest import mock

        timing, token = perf.begin()

        try:
            with mock.patch.object(perf, "sql_digest", side_effect=RuntimeError("falla de medicion")),                  mock.patch.object(bq_policy.GovernedJob, "_record_wait_unsafe", side_effect=RuntimeError("falla de medicion")):
                class OneRow(FakeJob):
                    def result(self, *a, **k):
                        return ["fila"]

                rows = governed(OneRow).query("SELECT 1").result()

                self.assertEqual(list(rows), ["fila"])
        finally:
            perf.end(token)

    def test_result_outside_a_request_returns_the_real_iterator(self):
        class RowsJob(FakeJob):
            def result(self, *a, **k):
                return ["fila"]

        self.assertEqual(governed(RowsJob).query("SELECT 1").result(), ["fila"])

    def test_no_context_is_a_noop(self):
        self.assertIsNone(perf.current())
        governed().query("SELECT 1").result()

        with perf.span(perf.CAT_STORAGE, "x"):
            pass

    def test_union_does_not_double_count_overlap(self):
        self.assertAlmostEqual(perf._union_ms([(0.0, 1.0), (0.5, 1.5), (3.0, 4.0)]), 2500.0)

    def test_fingerprint_ignores_literals_but_exact_includes_parameters(self):
        shape_a, exact_a = perf.sql_digest("SELECT * FROM t WHERE id = 'a' AND n = 1")
        shape_b, exact_b = perf.sql_digest("SELECT * FROM t WHERE id = 'b' AND n = 2")

        self.assertEqual(shape_a, shape_b)
        self.assertNotEqual(exact_a, exact_b)


class StorageTimingTests(unittest.TestCase):

    def run_with_timing(self, func):
        timing, token = perf.begin()

        try:
            result = func()
            return result, timing.summary(100.0)
        finally:
            perf.end(token)

    def test_gcs_request_is_timed_as_storage(self):
        from app.services.gcs_image_storage import GcsImageStorage

        class Session:
            def request(self, method, url, **kwargs):
                time.sleep(0.01)

                class Response:
                    status_code = 404

                return Response()

        storage = GcsImageStorage("catalog-manager-perf1-dev", session_factory=Session)
        result, summary = self.run_with_timing(lambda: storage.stat("clave"))

        self.assertIsNone(result)
        self.assertEqual(summary["storage_calls"], 1)
        self.assertGreaterEqual(summary["storage_ms"], 8)
        self.assertEqual(summary["operations"][0]["name"], "gcs_get")
        self.assertNotIn("clave", json.dumps(summary["operations"]))

    def test_ftp_connect_is_timed_and_failure_is_still_raised(self):
        from unittest import mock

        from app.services import ftp_service as ftp_module

        class FailingFtp:
            def __init__(self, *a, **k):
                pass

            def connect(self, **k):
                time.sleep(0.01)
                raise ConnectionRefusedError()

            def close(self):
                pass

        with mock.patch.object(ftp_module, "FTP_TLS", FailingFtp),              mock.patch.object(ftp_module, "tls_context", lambda: None),              mock.patch.object(ftp_module.settings, "ftp_security", "tls"):
            def attempt():
                with self.assertRaises(ConnectionRefusedError):
                    ftp_module.FTPService().connect()

            _, summary = self.run_with_timing(attempt)

        operation = summary["operations"][0]
        self.assertEqual(operation["name"], "ftp_connect")
        self.assertFalse(operation["ok"])
        self.assertGreaterEqual(summary["storage_ms"], 8)

    def test_logo_read_records_locate_and_download(self):
        from app.services import branding_storage

        class Folder:
            path = "/base/_branding/"

        class Ftp:
            def cwd(self, path):
                pass

            def nlst(self):
                return [branding_storage.BRANDING_DIR, "logo.png"]

            def retrbinary(self, command, callback):
                callback(b"datos")

            def quit(self):
                pass

        class Service:
            def _folder(self, folder):
                return folder

            def connect(self):
                return Ftp()

        filename = sorted(branding_storage.LOGO_FILENAMES)[0]

        class FtpWithFile(Ftp):
            def nlst(self):
                return [branding_storage.BRANDING_DIR, filename]

        Service.connect = lambda self: FtpWithFile()
        content, summary = self.run_with_timing(lambda: branding_storage.read_logo(Folder(), filename, 1000, service=Service()))

        self.assertEqual(content, b"datos")
        self.assertEqual([op["name"] for op in summary["operations"]], ["logo_locate", "logo_download"])

    def test_cache_events_are_counted(self):
        from app.utils.cache import TTLCache, cached_metadata, metadata_cache

        class Reader:
            @cached_metadata
            def read(self, key):
                return {"key": key}

        metadata_cache.clear()
        reader = Reader()

        def twice():
            reader.read("k")
            reader.read("k")

        _, summary = self.run_with_timing(twice)

        self.assertEqual(summary["cache"]["metadata_miss"], 1)
        self.assertEqual(summary["cache"]["metadata_hit"], 1)
        metadata_cache.clear()


if __name__ == "__main__":
    unittest.main()
