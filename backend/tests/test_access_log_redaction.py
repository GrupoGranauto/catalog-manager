"""SEC-HARDENING-LOGS: el access log de Uvicorn no persiste query strings.

Dos niveles: el filtro con registros del MISMO formato que escribe Uvicorn (casos de borde), y un Uvicorn REAL (h11) en
un hilo con la aplicacion real, peticiones HTTP reales y el logger `uvicorn.access` real. El control negativo corre el
mismo servidor SIN el filtro y comprueba que el canario SI aparece: sin el, la prueba no demostraria nada.

El canario es sintetico (`SEARCH_CANARY_DO_NOT_LOG`): ningun dato real.
"""

import http.client
import logging
import os
import socket
import threading
import time
import unittest

os.environ.setdefault("ENVIRONMENT", "test")

import uvicorn
from uvicorn.logging import AccessFormatter

from app.utils.access_log import ACCESS_LOGGER_NAME, QueryStringRedactionFilter, install_access_log_filter

CANARY = "SEARCH_CANARY_DO_NOT_LOG"
ACCESS_FORMAT = '%(client_addr)s - "%(request_line)s" %(status_code)s'


def uvicorn_record(path_with_query, status=200, method="GET", client="127.0.0.1:50000", http_version="1.1"):
    """Un registro con la forma exacta que construye Uvicorn: (cliente, metodo, ruta_con_query, version_http, estado)."""

    return logging.LogRecord(
        ACCESS_LOGGER_NAME,
        logging.INFO,
        __file__,
        0,
        '%s - "%s %s HTTP/%s" %d',
        (client, method, path_with_query, http_version, status),
        None,
    )


def render(record):
    return AccessFormatter(fmt=ACCESS_FORMAT, use_colors=False).format(record)


def apply_filter(record):
    QueryStringRedactionFilter().filter(record)

    return render(record)


class FilterUnitTests(unittest.TestCase):
    def test_simple_query_is_removed(self):
        line = apply_filter(uvicorn_record(f"/catalogs/abc/records?search={CANARY}"))

        self.assertNotIn(CANARY, line)
        self.assertNotIn("?", line)
        self.assertIn('"GET /catalogs/abc/records HTTP/1.1"', line)
        self.assertIn("200 OK", line)

    def test_negative_control_the_formatter_alone_does_include_the_canary(self):
        line = render(uvicorn_record(f"/catalogs/abc/records?search={CANARY}"))

        self.assertIn(CANARY, line)

    def test_multiple_repeated_and_encoded_parameters_are_all_removed(self):
        queries = [
            f"search={CANARY}&offset=0&filter=x",
            f"search={CANARY}&search=otro",
            "email=correo%40ejemplo.com&q=nombre+apellido",
            "q=%E2%9C%93uni%2Fcode&x=a%20b",
            "q=ñandú",
            "token=abc.def.ghi",
            "a=1&&b=2&c",
            "",
        ]

        for query in queries:
            with self.subTest(query=query):
                line = apply_filter(uvicorn_record(f"/organizations/o1/catalogs?{query}"))

                self.assertNotIn("?", line)
                self.assertNotIn("correo", line)
                self.assertNotIn("nombre", line)
                self.assertNotIn("uni", line)
                self.assertNotIn("abc.def", line)
                self.assertNotIn(CANARY, line)
                self.assertIn('"GET /organizations/o1/catalogs HTTP/1.1"', line)

    def test_path_method_version_client_and_status_are_preserved_for_every_status(self):
        for status, phrase in [(200, "OK"), (400, "Bad Request"), (401, "Unauthorized"), (403, "Forbidden"), (404, "Not Found"), (422, "Unprocessable"), (500, "Internal Server Error")]:
            with self.subTest(status=status):
                record = uvicorn_record(f"/catalogs/0470bace/schema?search={CANARY}", status=status, method="POST", client="10.0.1.6:36714")
                line = apply_filter(record)

                self.assertEqual(line.split(" - ")[0], "10.0.1.6:36714")
                self.assertIn('"POST /catalogs/0470bace/schema HTTP/1.1"', line)
                self.assertIn(f" {status} ", f" {line.rsplit('"', 1)[1].strip()} ")
                self.assertNotIn(CANARY, line)

    def test_request_without_query_is_unchanged(self):
        record = uvicorn_record("/health")
        before = render(uvicorn_record("/health"))

        self.assertEqual(apply_filter(record), before)
        self.assertEqual(record.args, ("127.0.0.1:50000", "GET", "/health", "1.1", 200))

    def test_path_with_escaped_question_mark_is_not_truncated(self):
        # Uvicorn escapa la ruta: un `?` literal de la ruta llega como %3F; solo el `?` de la query corta.
        line = apply_filter(uvicorn_record(f"/a%3Fb/records?search={CANARY}"))

        self.assertIn('"GET /a%3Fb/records HTTP/1.1"', line)
        self.assertNotIn(CANARY, line)

    def test_unexpected_record_shapes_fail_safe(self):
        shapes = [
            logging.LogRecord(ACCESS_LOGGER_NAME, logging.INFO, __file__, 0, f'GET /x?search={CANARY} HTTP/1.1 200', (), None),
            logging.LogRecord(ACCESS_LOGGER_NAME, logging.INFO, __file__, 0, '%s %s', ("GET", f"/x?search={CANARY}"), None),
            logging.LogRecord(ACCESS_LOGGER_NAME, logging.INFO, __file__, 0, '%s - "%s %s HTTP/%s" %d %s', ("c", "GET", f"/x?search={CANARY}", "1.1", 200, "extra"), None),
            logging.LogRecord(ACCESS_LOGGER_NAME, logging.INFO, __file__, 0, '%s - "%s %s HTTP/%s" %d', ("c", "GET", b"/x?search=" + CANARY.encode(), "1.1", 200), None),
        ]

        for record in shapes:
            with self.subTest(msg=record.msg):
                QueryStringRedactionFilter().filter(record)

                self.assertNotIn(CANARY, record.getMessage())

    def test_filter_never_drops_the_record(self):
        self.assertTrue(QueryStringRedactionFilter().filter(uvicorn_record(f"/x?search={CANARY}")))
        self.assertTrue(QueryStringRedactionFilter().filter(logging.LogRecord(ACCESS_LOGGER_NAME, logging.INFO, __file__, 0, "otro", (), None)))

    def test_install_is_idempotent_and_targets_only_the_access_logger(self):
        access_logger = logging.getLogger(ACCESS_LOGGER_NAME)
        install_access_log_filter()
        install_access_log_filter()

        ours = [f for f in access_logger.filters if isinstance(f, QueryStringRedactionFilter)]

        self.assertEqual(len(ours), 1)
        self.assertFalse([f for f in logging.getLogger("uvicorn.error").filters if isinstance(f, QueryStringRedactionFilter)])
        self.assertFalse([f for f in logging.getLogger("app.perf").filters if isinstance(f, QueryStringRedactionFilter)])

    def test_configure_logging_installs_the_filter(self):
        from app.utils.error_handling import configure_logging

        access_logger = logging.getLogger(ACCESS_LOGGER_NAME)

        for existing in [f for f in access_logger.filters if isinstance(f, QueryStringRedactionFilter)]:
            access_logger.removeFilter(existing)

        configure_logging()

        self.assertTrue([f for f in access_logger.filters if isinstance(f, QueryStringRedactionFilter)])


class Capture(logging.Handler):
    def __init__(self, formatter):
        super().__init__(logging.INFO)
        self.setFormatter(formatter)
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))

        return sock.getsockname()[1]


class RealUvicornTests(unittest.TestCase):
    """Uvicorn real (h11) + la aplicacion real + peticiones HTTP reales."""

    def setUp(self):
        self.access_logger = logging.getLogger(ACCESS_LOGGER_NAME)
        self.saved_filters = list(self.access_logger.filters)
        self.access = Capture(AccessFormatter(fmt=ACCESS_FORMAT, use_colors=False))
        self.timing = Capture(logging.Formatter("%(message)s"))

    def tearDown(self):
        for existing in list(self.access_logger.filters):
            self.access_logger.removeFilter(existing)

        for existing in self.saved_filters:
            self.access_logger.addFilter(existing)

    def run_requests(self, with_filter, requests):
        from app.main import app

        for existing in list(self.access_logger.filters):
            if isinstance(existing, QueryStringRedactionFilter):
                self.access_logger.removeFilter(existing)

        if with_filter:
            install_access_log_filter()

        port = free_port()
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", proxy_headers=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        deadline = time.time() + 20

        while not server.started and time.time() < deadline:
            time.sleep(0.05)

        self.assertTrue(server.started, "Uvicorn no arranco")

        # El logger lo configura Uvicorn al crear la Config; el capturador se une despues, antes de las peticiones.
        self.access_logger.addHandler(self.access)
        logging.getLogger("app.perf").addHandler(self.timing)

        statuses = []

        try:
            for method, target in requests:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                connection.request(method, target)
                statuses.append(connection.getresponse().status)
                connection.close()

            time.sleep(0.3)
        finally:
            self.access_logger.removeHandler(self.access)
            logging.getLogger("app.perf").removeHandler(self.timing)
            server.should_exit = True
            thread.join(timeout=10)

        return statuses

    REQUESTS = [
        ("GET", f"/health?search={CANARY}"),
        ("GET", f"/organizations?search={CANARY}&offset=0&filter=correo%40ejemplo.com"),
        ("GET", "/catalogs/abc/records?search=nombre+apellido&search=%E2%9C%93uni%2Fcode&x=a%20b"),
        ("GET", f"/no-existe?token={CANARY}"),
        ("GET", "/health"),
    ]

    def test_negative_control_without_the_filter_the_canary_is_in_the_real_access_log(self):
        statuses = self.run_requests(False, self.REQUESTS)

        joined = "\n".join(self.access.lines)

        self.assertEqual(statuses, [200, 401, 401, 404, 200])
        self.assertIn(CANARY, joined)
        self.assertIn("correo%40ejemplo.com", joined)

    def test_with_the_filter_no_query_parameter_reaches_the_real_access_log(self):
        statuses = self.run_requests(True, self.REQUESTS)

        joined = "\n".join(self.access.lines)

        self.assertEqual(statuses, [200, 401, 401, 404, 200])
        self.assertEqual(len(self.access.lines), 5)
        self.assertNotIn("?", joined)
        self.assertNotIn(CANARY, joined)
        self.assertNotIn("correo", joined)
        self.assertNotIn("nombre", joined)
        self.assertNotIn("uni%2Fcode", joined)
        self.assertNotIn("a%20b", joined)

        # Ruta, metodo, version y estado siguen visibles.
        self.assertIn('"GET /health HTTP/1.1" 200', self.access.lines[0])
        self.assertIn('"GET /organizations HTTP/1.1" 401', self.access.lines[1])
        self.assertIn('"GET /catalogs/abc/records HTTP/1.1" 401', self.access.lines[2])
        self.assertIn('"GET /no-existe HTTP/1.1" 404', self.access.lines[3])
        self.assertIn('"GET /health HTTP/1.1" 200', self.access.lines[4])

        # request_timing (app.perf) nunca llevo la query: usa la plantilla de la ruta.
        timing = "\n".join(self.timing.lines)

        self.assertIn('"path":"/catalogs/{catalog_id}/records"', timing)
        self.assertNotIn(CANARY, timing)
        self.assertNotIn("?", timing)


if __name__ == "__main__":
    unittest.main()
