"""A-14: cabeceras de seguridad de la API en las respuestas relevantes, contra la app ASGI real.

Solo valida las cabeceras y que no se rompa lo de A-10 (CORS, X-Request-ID, 500 generico, 413,
401): no repite las pruebas de errores.

    python -m unittest discover -s tests -v
"""

import asyncio
import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import APIRouter, HTTPException

    from app.main import app
    from app.utils import security_headers as sh

ORIGIN = "http://localhost:3000"
MB = 1024 * 1024

probe = APIRouter(prefix="/__a14")


@probe.get("/ok")
def ok():
    return {"ok": True}


@probe.get("/forbidden")
def forbidden():
    raise HTTPException(status_code=403, detail="no")


@probe.get("/boom")
def boom():
    raise RuntimeError("detalle interno")


@probe.get("/own-header")
def own_header():
    from fastapi.responses import JSONResponse

    return JSONResponse({"ok": True}, headers={"X-Frame-Options": "SAMEORIGIN"})


async def arequest(method, path, headers=(), origin=None):
    request_headers = [(k.lower().encode(), v.encode()) for k, v in headers]

    if origin:
        request_headers.append((b"origin", origin.encode()))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": b"", "headers": request_headers,
        "scheme": "http", "server": ("test", 80), "client": ("127.0.0.1", 1), "root_path": "",
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")

    return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}


def get(path, **kwargs):
    return asyncio.run(arequest("GET", path, **kwargs))


class SecurityHeadersOnResponses(unittest.TestCase):
    def setUp(self):
        routes = app.router.routes
        before = list(routes)
        app.include_router(probe)
        self.addCleanup(lambda: routes.__setitem__(slice(None), before))

    def assertHeaders(self, headers, production=False):
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["content-security-policy"], sh.API_CSP)
        self.assertEqual("strict-transport-security" in headers, production)

    def test_200(self):
        status, headers = get("/__a14/ok")

        self.assertEqual(status, 200)
        self.assertHeaders(headers)

    def test_401_403_404(self):
        for path, expected in (("/organizations", 401), ("/__a14/forbidden", 403), ("/no-existe", 404)):
            with self.subTest(path=path):
                status, headers = get(path)

                self.assertEqual(status, expected)
                self.assertHeaders(headers)

    def test_413(self):
        status, headers = asyncio.run(arequest(
            "POST", "/catalogs/import-file",
            headers=[("content-type", "multipart/form-data; boundary=x"), ("content-length", str(80 * MB))],
            origin=ORIGIN))

        self.assertEqual(status, 413)
        self.assertHeaders(headers)

    def test_500_generico_conserva_todo_lo_de_a10(self):
        with self.assertLogs("app", level="ERROR"):
            status, headers = get("/__a14/boom", origin=ORIGIN)

        self.assertEqual(status, 500)
        self.assertHeaders(headers)
        self.assertEqual(headers["access-control-allow-origin"], ORIGIN)       # CORS
        self.assertTrue(headers["x-request-id"])                                 # X-Request-ID

    def test_preflight_cors(self):
        status, headers = asyncio.run(arequest(
            "OPTIONS", "/organizations", origin=ORIGIN,
            headers=[("access-control-request-method", "GET"), ("access-control-request-headers", "authorization")]))

        self.assertEqual(status, 200)
        self.assertHeaders(headers)
        self.assertEqual(headers["access-control-allow-origin"], ORIGIN)
        self.assertTrue(headers["x-request-id"])

    def test_no_pisa_una_cabecera_que_la_respuesta_ya_trae(self):
        _, headers = get("/__a14/own-header")

        self.assertEqual(headers["x-frame-options"], "SAMEORIGIN")

    def test_la_documentacion_interactiva_no_lleva_la_csp_de_la_api(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            headers = dict(sh.security_headers_for(path, production=False))

            self.assertNotIn(b"content-security-policy", headers, path)
            self.assertEqual(headers[b"x-content-type-options"], b"nosniff")

    def test_hsts_solo_en_produccion_sin_includesubdomains_ni_preload(self):
        dev = dict(sh.security_headers_for("/x", production=False))
        prod = dict(sh.security_headers_for("/x", production=True))

        self.assertNotIn(b"strict-transport-security", dev)

        value = prod[b"strict-transport-security"].decode()

        self.assertEqual(value, f"max-age={sh.HSTS_MAX_AGE_SECONDS}")
        self.assertNotIn("includeSubDomains", value)
        self.assertNotIn("preload", value)
        self.assertGreaterEqual(sh.HSTS_MAX_AGE_SECONDS, 31536000)


class ApiCspIsStrict(unittest.TestCase):
    def test_politica_de_la_api(self):
        directives = {d.split()[0]: d.split()[1:] for d in sh.API_CSP.split("; ")}

        self.assertEqual(directives["default-src"], ["'none'"])
        self.assertEqual(directives["frame-ancestors"], ["'none'"])
        self.assertNotIn("*", sh.API_CSP)

    def test_la_app_en_produccion_agrega_hsts(self):
        names = {m.cls.__name__: m for m in app.user_middleware}

        self.assertIn("SecurityHeadersMiddleware", names)
        self.assertIn("production", names["SecurityHeadersMiddleware"].kwargs)


if __name__ == "__main__":
    unittest.main()
