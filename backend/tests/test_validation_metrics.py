"""DASH-02: los 400 ordinarios se cuentan en agregado, sin valores, cuerpos ni datos personales. Sin red ni BigQuery."""

import asyncio
import json
import unittest
from unittest import mock

from fastapi import FastAPI, HTTPException
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.main import app, counted_http_exception_handler
from app.utils import ops_events, validation_metrics
from tests import test_authorization

SECRET = "dato-capturado-9137 persona@example.com"
CATALOG = "00000000-0000-4000-8000-000000000101"
ORGANIZATION = "00000000-0000-4000-8000-0000000000a1"


# App de prueba aparte (no se toca el inventario de rutas de la real) con el MISMO manejador que registra app.main.
probe = FastAPI()
probe.add_exception_handler(StarletteHTTPException, counted_http_exception_handler)


@probe.get("/_dash02/organizations/{organization_id}/catalogs/{catalog_id}/fail")
def _fail(organization_id: str, catalog_id: str, status: int = 400, coded: bool = True):
    detail = {"code": "REQUIRED_FIELD", "message": SECRET} if coded else SECRET
    raise HTTPException(status_code=status, detail=detail, headers={"X-Probe": "si"})


def get(query="", catalog=CATALOG, organization=ORGANIZATION):
    path = f"/_dash02/organizations/{organization}/catalogs/{catalog}/fail{query}"
    with mock.patch.object(test_authorization, "app", probe):
        return asyncio.run(test_authorization.arequest("GET", path))


class ValidationMetricsTests(unittest.TestCase):
    def setUp(self):
        validation_metrics.flush(force=True)

    def lines(self):
        with self.assertLogs(ops_events.OPS_LOGGER_NAME, level="INFO") as captured:
            validation_metrics.flush(force=True)

        return [record.ops for record in captured.records]

    def test_the_real_app_registers_the_counting_handler(self):
        self.assertIs(app.exception_handlers[StarletteHTTPException], counted_http_exception_handler)

    def test_same_400_is_aggregated_into_one_line_with_route_template_and_ids(self):
        for _ in range(3):
            get()

        [line] = self.lines()

        self.assertEqual(line["event"], "VALIDATION_REJECTED")
        self.assertEqual(line["count"], 3)
        self.assertEqual(line["route"], "/_dash02/organizations/{organization_id}/catalogs/{catalog_id}/fail")
        self.assertEqual((line["method"], line["status_code"]), ("GET", 400))
        self.assertEqual(line["error_code"], "REQUIRED_FIELD")
        self.assertEqual((line["catalog_id"], line["organization_id"]), (CATALOG, ORGANIZATION))

    def test_no_message_query_or_request_id_reaches_the_log(self):
        get("?coded=false&texto=persona@example.com")
        get()
        dumped = json.dumps(self.lines())

        self.assertNotIn("9137", dumped)
        self.assertNotIn("example.com", dumped)
        self.assertNotIn("request_id", dumped)
        self.assertIn("SIN_CODIGO", dumped)

    def test_an_invalid_identifier_is_dropped_not_copied(self):
        get(catalog="persona@example.com")
        [line] = self.lines()

        self.assertNotIn("catalog_id", line)

    def test_only_uuids_are_accepted_as_identifiers(self):
        for text in ("cat-1", "cualquier-texto-sin-token-1234", "0" * 36):
            get(catalog=text)

        [line] = self.lines()

        self.assertEqual(line["count"], 3)
        self.assertNotIn("catalog_id", line)

        get(catalog=CATALOG.upper())
        self.assertEqual(self.lines()[0]["catalog_id"], CATALOG)

    def test_response_is_the_framework_one(self):
        status, headers, body = get()

        self.assertEqual(status, 400)
        self.assertEqual(headers["x-probe"], "si")
        self.assertEqual(json.loads(body), {"detail": {"code": "REQUIRED_FIELD", "message": SECRET}})

    def test_other_statuses_are_not_counted(self):
        for status in (401, 403, 404, 409, 428):
            self.assertEqual(get(f"?status={status}")[0], status)

        with self.assertNoLogs(ops_events.OPS_LOGGER_NAME, level="INFO"):
            validation_metrics.flush(force=True)

    def test_flush_waits_for_the_window(self):
        clock = mock.patch.object(validation_metrics.time, "monotonic")

        with clock as monotonic:
            monotonic.return_value = 1000.0
            validation_metrics.record({"method": "POST"})

            with self.assertNoLogs(ops_events.OPS_LOGGER_NAME, level="INFO"):
                validation_metrics.flush()

            monotonic.return_value = 1000.0 + validation_metrics.WINDOW_SECONDS

            with self.assertLogs(ops_events.OPS_LOGGER_NAME, level="INFO") as captured:
                validation_metrics.flush()

        self.assertEqual(captured.records[0].ops["window_seconds"], validation_metrics.WINDOW_SECONDS)

    def test_distinct_keys_are_bounded(self):
        with mock.patch.object(validation_metrics, "MAX_KEYS", 2):
            for index in range(5):
                validation_metrics.record({"method": "GET", "path_params": {"catalog_id": f"00000000-0000-4000-8000-{index:012d}"}})

            lines = self.lines()

        self.assertEqual(len(lines), 3)
        self.assertEqual([line["count"] for line in lines if line["error_code"] == "OTROS"], [3])

    def test_resource_ids_stay_out_of_every_other_event(self):
        record = ops_events.build_event(ops_events.OpsEvent.UNHANDLED_ERROR, ops_events.Severity.ERROR,
                                        catalog_id="c1", organization_id="o1", count=2, error_code="X")

        self.assertFalse({"catalog_id", "organization_id", "count", "error_code"} & set(record))

    def test_a_broken_scope_never_raises(self):
        validation_metrics.record(None)


if __name__ == "__main__":
    unittest.main()
