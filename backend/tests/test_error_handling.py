"""A-10: errores inesperados sin detalles internos, identificador por peticion y logs.

Todo contra la app ASGI real (`app.main.app`): se le agregan rutas de prueba que lanzan cada
tipo de error y se las quita al terminar. Sin red ni BigQuery: dobles.

    python -m unittest discover -s tests -v
"""

import asyncio
import ftplib
import json
import logging
import os
import re
import unittest
import uuid
from pathlib import Path
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import APIRouter, HTTPException
    from google.api_core import exceptions as google_exceptions
    from pydantic import BaseModel
    from starlette.responses import StreamingResponse

    from app.main import app
    from app.routes import images as images_routes
    from app.routes import organizations as organizations_routes
    from app.services import auth_service as auth_mod
    from app.services import bq_policy
    from app.services import catalog_import_service as import_mod
    from app.services.ftp_service import (
        MSG_FILENAME,
        MSG_PATH,
        UnsafeFtpFilename,
        UnsafeFtpPath,
    )
    from app.utils import error_handling as eh
    from app.utils.auth import get_current_user, require_super_admin

from test_import_records import ImportBase, make_csv, HEADERS

SECRET = "SECRET_INTERNAL_PATH /home/deploy/app SELECT * FROM `base-maestra-gn.catalog_manager.usuarios`"
LEAK_MARKERS = ("SECRET_INTERNAL_PATH", "/home/", "SELECT", "RuntimeError", "Traceback", "base-maestra-gn")
ORIGIN = "http://localhost:3000"
MB = 1024 * 1024


def secret_text(*extra) -> str:
    return SECRET + " " + " ".join(extra)


class Payload(BaseModel):
    nombre: str
    edad: int


# --- rutas de prueba -------------------------------------------------------------------

probe = APIRouter(prefix="/__a10")


@probe.get("/boom")
def boom():
    raise RuntimeError(secret_text())


@probe.get("/boom-async")
async def boom_async():
    await asyncio.sleep(0)
    raise RuntimeError(secret_text())


@probe.get("/boom-logging")
def boom_logging():
    logging.getLogger("app.test_a10").info("dentro de una ruta sincrona")
    raise RuntimeError(secret_text())


@probe.get("/http/{code}")
def http_error(code: int):
    raise HTTPException(status_code=code, detail="mensaje seguro", headers={"Retry-After": "7"})


@probe.get("/unauthorized")
def unauthorized():
    raise auth_mod.unauthorized()


@probe.get("/forbidden")
def forbidden():
    raise auth_mod.forbidden()


@probe.post("/validate")
def validate(data: Payload):
    return {"ok": True}


@probe.get("/budget")
def budget():
    raise bq_policy.QueryBudgetExceeded()


@probe.get("/unsafe-name")
def unsafe_name():
    raise UnsafeFtpFilename(secret_text())      # el texto de la excepcion NO debe salir


@probe.get("/unsafe-path")
def unsafe_path():
    raise UnsafeFtpPath(secret_text())


@probe.get("/bq-bad-request")
def bq_bad_request():
    raise google_exceptions.BadRequest(secret_text("Query exceeded limit for bytes billed"))


@probe.get("/bq-unavailable")
def bq_unavailable():
    raise google_exceptions.ServiceUnavailable(secret_text())


@probe.get("/ftp-error")
def ftp_error():
    raise ftplib.error_perm("550 /public_html/Fotos/x: ftp.servidor-real.mx usuario fotos@dominio.mx")


@probe.get("/stream-then-fail")
async def stream_then_fail():
    async def body():
        yield b"parte"
        raise RuntimeError(secret_text())

    return StreamingResponse(body())


# --- cliente ASGI minimo ---------------------------------------------------------------


async def arequest(method, path, headers=(), query="", body=b"", origin=None):
    request_headers = [(k.lower().encode(), v.encode()) for k, v in headers]

    if origin:
        request_headers.append((b"origin", origin.encode()))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": query.encode(), "headers": request_headers,
        "scheme": "http", "server": ("test", 80), "client": ("127.0.0.1", 1), "root_path": "",
    }
    sent_body = [body]
    sent = []

    async def receive():
        if sent_body:
            return {"type": "http.request", "body": sent_body.pop(), "more_body": False}

        await asyncio.sleep(3600)

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")
    data = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")

    return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}, data


def request(method, path, **kwargs):
    return asyncio.run(arequest(method, path, **kwargs))


def get(path, **kwargs):
    return request("GET", path, **kwargs)


class AppWithProbes(unittest.TestCase):
    def setUp(self):
        routes = app.router.routes
        before = list(routes)
        app.include_router(probe)
        self.addCleanup(lambda: routes.__setitem__(slice(None), before))
        self.addCleanup(app.dependency_overrides.clear)

    def assertNoLeak(self, text):
        for marker in LEAK_MARKERS:
            self.assertNotIn(marker, text, marker)


# ---------------------------------------------------------------------------
# 1) Excepcion inesperada: 500 generico, traceback solo en el log
# ---------------------------------------------------------------------------
class UnexpectedError(AppWithProbes):
    def test_500_generico_sin_detalles_internos(self):
        for path in ("/__a10/boom", "/__a10/boom-async"):
            with self.subTest(path=path):
                with self.assertLogs("app", level="ERROR"):
                    status, headers, body = get(path)

                text = body.decode("utf-8")

                self.assertEqual(status, 500)
                self.assertEqual(headers["content-type"], "application/json")
                self.assertIn(eh.MSG_INTERNAL_ERROR, text)
                self.assertNoLeak(text)
                self.assertNoLeak(str(headers))

    def test_el_cuerpo_solo_tiene_detail_y_request_id(self):
        import json

        with self.assertLogs("app", level="ERROR"):
            _, headers, body = get("/__a10/boom")

        data = json.loads(body)

        self.assertEqual(set(data), {"detail", "request_id"})
        self.assertEqual(data["detail"], eh.MSG_INTERNAL_ERROR)
        self.assertEqual(data["request_id"], headers["x-request-id"])

    def test_el_traceback_queda_en_el_log_con_el_request_id(self):
        with self.assertLogs("app", level="ERROR") as logs:
            _, headers, _ = get("/__a10/boom", headers=[("Authorization", "Bearer TOKEN-SECRETO-123")])

        records = [r for r in logs.records if r.levelno == logging.ERROR]

        self.assertEqual(len(records), 1)

        record = records[0]
        formatted = logging.Formatter(eh.LOG_FORMAT).format(record)

        self.assertEqual(record.request_id, headers["x-request-id"])
        self.assertIn(headers["x-request-id"], formatted)
        self.assertIn("GET /__a10/boom", formatted)
        self.assertIn("RuntimeError", formatted)                  # tipo de excepcion
        self.assertIn("Traceback (most recent call last)", formatted)
        self.assertIsInstance(record.exc_info[1], RuntimeError)
        self.assertIn("SECRET_INTERNAL_PATH", formatted)          # el detalle SI queda en el log

    def test_los_logs_no_incluyen_cabeceras_ni_cuerpo_ni_query(self):
        with self.assertLogs("app", level="ERROR") as logs:
            get(
                "/__a10/boom",
                headers=[("Authorization", "Bearer TOKEN-SECRETO-123"), ("Cookie", "sesion=COOKIE-SECRETA")],
                query="search=DATO-DE-CLIENTE&filters=%5B%5D",
                body=b"CUERPO-PRIVADO",
            )

        text = "\n".join(logging.Formatter(eh.LOG_FORMAT).format(r) for r in logs.records)

        for private in ("TOKEN-SECRETO-123", "COOKIE-SECRETA", "DATO-DE-CLIENTE", "CUERPO-PRIVADO"):
            self.assertNotIn(private, text)

    def test_ruta_sincrona_en_el_pool_de_hilos_conserva_el_request_id(self):
        with self.assertLogs("app", level="INFO") as logs:
            _, headers, _ = get("/__a10/boom-logging")

        records = [r for r in logs.records if r.name != "app.perf"]   # PERF-1: el log de latencia es aparte
        ids = {r.request_id for r in records}

        self.assertEqual(ids, {headers["x-request-id"]})
        self.assertEqual(len(records), 2)                    # el log de la ruta + el del error

    def test_error_dentro_de_un_flujo_en_segundo_plano_tambien_es_seguro(self):
        # run_in_threadpool (como las importaciones de A-08) propaga la excepcion a la ruta.
        from starlette.concurrency import run_in_threadpool

        router = APIRouter()

        @router.get("/__a10/threadpool")
        async def threadpool_route():
            def work():
                raise RuntimeError(secret_text())

            await run_in_threadpool(work)

        app.include_router(router)

        with self.assertLogs("app", level="ERROR"):
            status, _, body = get("/__a10/threadpool")

        self.assertEqual(status, 500)
        self.assertNoLeak(body.decode("utf-8"))

    def test_respuesta_ya_iniciada_no_se_reemplaza_pero_se_registra(self):
        with self.assertLogs("app", level="ERROR") as logs:
            with self.assertRaises(RuntimeError):
                get("/__a10/stream-then-fail")

        self.assertEqual(len(logs.records), 1)


# ---------------------------------------------------------------------------
# 2) Errores controlados conservan su codigo, mensaje y cabeceras
# ---------------------------------------------------------------------------
class PreservedErrors(AppWithProbes):
    def test_http_exception_conserva_codigo_mensaje_y_cabeceras(self):
        for code in (400, 403, 404, 409, 413, 422, 503):
            with self.subTest(code=code):
                status, headers, body = get(f"/__a10/http/{code}")

                self.assertEqual(status, code)
                self.assertIn(b"mensaje seguro", body)
                self.assertEqual(headers["retry-after"], "7")
                self.assertIn("x-request-id", headers)

    def test_401_conserva_www_authenticate_y_mensaje_generico(self):
        status, headers, body = get("/__a10/unauthorized")

        self.assertEqual(status, 401)
        self.assertEqual(headers["www-authenticate"], "Bearer")
        self.assertIn(auth_mod.MSG_UNAUTHENTICATED.encode(), body)

    def test_403_generico(self):
        status, _, body = get("/__a10/forbidden")

        self.assertEqual(status, 403)
        self.assertIn(auth_mod.MSG_FORBIDDEN.encode(), body)

    def test_sin_token_en_una_ruta_real_es_401(self):
        status, headers, body = get("/organizations")

        self.assertEqual(status, 401)
        self.assertEqual(headers["www-authenticate"], "Bearer")
        self.assertIn(auth_mod.MSG_UNAUTHENTICATED.encode(), body)

    def test_token_invalido_en_una_ruta_real_es_401_sin_detalles(self):
        status, headers, body = get("/organizations", headers=[("Authorization", "Bearer no-es-un-token")])

        self.assertEqual(status, 401)
        self.assertEqual(headers["www-authenticate"], "Bearer")
        self.assertIn(auth_mod.MSG_UNAUTHENTICATED.encode(), body)

    def test_validacion_de_fastapi_sigue_siendo_422(self):
        for body in (b'{"nombre": "Ana", "edad": "no-es-numero"}', b"{no es json", b"{}", b"[]"):
            with self.subTest(body=body):
                status, headers, data = request(
                    "POST", "/__a10/validate", headers=[("content-type", "application/json")], body=body)

                self.assertEqual(status, 422)
                self.assertIn("x-request-id", headers)
                self.assertNotIn(b"Traceback", data)

    def test_presupuesto_de_bigquery_sigue_siendo_422_generico(self):
        status, _, body = get("/__a10/budget")

        self.assertEqual(status, 422)
        self.assertIn(bq_policy.MSG_BUDGET_EXCEEDED.encode("utf-8"), body)

    def test_nombre_o_ruta_ftp_no_permitidos_siguen_siendo_400_con_mensaje_constante(self):
        for path, message in (("/__a10/unsafe-name", MSG_FILENAME), ("/__a10/unsafe-path", MSG_PATH)):
            with self.subTest(path=path):
                status, _, body = get(path)

                self.assertEqual(status, 400)
                self.assertIn(message.encode("utf-8"), body)
                self.assertNoLeak(body.decode("utf-8"))

    def test_413_de_las_subidas_sigue_igual_y_con_request_id(self):
        for path in ("/images/catalogs/c1/records/r1", "/catalogs/preview-file"):
            with self.subTest(path=path):
                status, headers, body = request(
                    "POST", path,
                    headers=[("content-type", "multipart/form-data; boundary=xyz"), ("content-length", str(80 * MB))],
                    origin=ORIGIN)

                self.assertEqual(status, 413)
                self.assertEqual(headers["access-control-allow-origin"], ORIGIN)
                self.assertTrue(headers["x-request-id"])


# ---------------------------------------------------------------------------
# 3) Errores de BigQuery / FTP: nunca el mensaje original
# ---------------------------------------------------------------------------
class ExternalErrors(AppWithProbes):
    def test_error_inesperado_de_bigquery_es_500_generico(self):
        with self.assertLogs("app", level="ERROR"):
            status, _, body = get("/__a10/bq-bad-request")

        self.assertEqual(status, 500)
        self.assertNoLeak(body.decode("utf-8"))
        self.assertNotIn(b"bytes billed", body)

    def test_bigquery_503_es_503_generico(self):
        with self.assertLogs("app", level="ERROR"):
            status, _, body = get("/__a10/bq-unavailable")

        self.assertEqual(status, 503)
        self.assertIn(eh.MSG_SERVICE_UNAVAILABLE.encode("utf-8"), body)
        self.assertNoLeak(body.decode("utf-8"))

    def test_error_de_ftp_es_500_generico(self):
        with self.assertLogs("app", level="ERROR") as logs:
            status, _, body = get("/__a10/ftp-error")

        # El detalle real SI queda en el log del servidor (donde se investiga); al navegador no llega.
        self.assertIn("550 /public_html/Fotos/x", "\n".join(logs.output))

        payload = json.loads(body.decode("utf-8"))

        self.assertEqual(status, 500)

        # El request_id es un UUID aleatorio (puede contener "550" por azar): se excluye de la busqueda y se comprueba aparte que sea un identificador y nada mas.
        request_id = payload.pop("request_id")
        self.assertRegex(request_id, r"^[0-9a-f-]{36}$")

        # Lo que queda (detail, message, error...) debe ser exactamente el mensaje generico, sin nada del FTP.
        self.assertEqual(set(payload), {"detail"})
        self.assertEqual(payload["detail"], "Ocurrió un error interno")

        text = json.dumps(payload, ensure_ascii=False)

        for leak in ("550", "servidor-real", "public_html", "fotos@dominio", "ftplib", "error_perm"):
            self.assertNotIn(leak, text)

    def test_listado_de_organizaciones_ya_no_devuelve_el_error_de_bigquery(self):
        app.dependency_overrides[get_current_user] = lambda: {"usuario_id": "u", "is_super_admin": True, "roles": []}

        with mock.patch.object(organizations_routes.metadata_cache, "get", return_value=(False, None)):
            with mock.patch.object(
                organizations_routes.bigquery_service, "query_to_list",
                side_effect=google_exceptions.BadRequest(secret_text()),
            ):
                with self.assertLogs("app", level="ERROR"):
                    status, _, body = get("/organizations")

        self.assertEqual(status, 500)
        self.assertNoLeak(body.decode("utf-8"))

    def test_importacion_no_devuelve_el_error_de_bigquery_por_fila(self):
        class Importing(ImportBase):
            def runTest(self):
                pass

        case = Importing()
        case.setUp()
        self.addCleanup(case.doCleanups)

        real_query = case.client.query

        def failing(sql, job_config=None):
            if "INSERT INTO" in sql:
                raise google_exceptions.BadRequest(secret_text("Query exceeded limit for bytes billed"))

            return real_query(sql, job_config)

        case.client.query = failing

        with self.assertLogs("app", level="ERROR") as logs:
            result = case.run_import([["1", "Ana", "30", "1500.50", "Si", "2026-01-31"]])

        joined = " ".join(result["errores"])

        self.assertEqual(result["registros_insertados"], 0)
        self.assertEqual(result["filas_omitidas"], 1)
        self.assertEqual(result["errores"], [f"Fila 2: {import_mod.MSG_CHUNK_FAILED}"])
        self.assertNoLeak(joined)
        self.assertNotIn("bytes billed", joined)
        self.assertIn("SECRET_INTERNAL_PATH", logging.Formatter(eh.LOG_FORMAT).format(logs.records[0]))

    def test_importacion_rechazada_por_presupuesto_conserva_su_mensaje_seguro(self):
        message = import_mod.chunk_error_message(bq_policy.QueryBudgetExceeded())

        self.assertEqual(message, bq_policy.MSG_BUDGET_EXCEEDED)


# ---------------------------------------------------------------------------
# 4) Request ID
# ---------------------------------------------------------------------------
class RequestId(AppWithProbes):
    def test_todas_las_respuestas_llevan_un_uuid_v4(self):
        cases = [
            ("GET", "/health"),
            ("GET", "/organizations"),                 # 401
            ("GET", "/__a10/http/403"),
            ("GET", "/__a10/http/404"),
            ("GET", "/__a10/boom"),                    # 500
            ("GET", "/ruta-que-no-existe"),            # 404 de Starlette
        ]

        for method, path in cases:
            with self.subTest(path=path):
                with self.assertLogs("app", level="DEBUG"):
                    logging.getLogger("app").debug("mantiene assertLogs contento")
                    status, headers, _ = request(method, path)

                parsed = uuid.UUID(headers["x-request-id"])

                self.assertEqual(parsed.version, 4)
                self.assertEqual(str(parsed), headers["x-request-id"])

    def test_el_413_y_el_preflight_cors_tambien_llevan_request_id(self):
        _, headers, _ = request(
            "POST", "/catalogs/import-file",
            headers=[("content-type", "multipart/form-data; boundary=xyz"), ("content-length", str(80 * MB))])
        self.assertEqual(uuid.UUID(headers["x-request-id"]).version, 4)

        status, headers, _ = request(
            "OPTIONS", "/organizations", origin=ORIGIN,
            headers=[("access-control-request-method", "GET"), ("access-control-request-headers", "authorization")])
        self.assertEqual(status, 200)
        self.assertEqual(uuid.UUID(headers["x-request-id"]).version, 4)

    def test_ids_distintos_en_peticiones_concurrentes_y_cada_log_con_su_id(self):
        async def run():
            return await asyncio.gather(*[arequest("GET", "/__a10/boom-async") for _ in range(25)])

        with self.assertLogs("app", level="ERROR") as logs:
            responses = asyncio.run(run())

        ids = [headers["x-request-id"] for _, headers, _ in responses]

        self.assertEqual(len(set(ids)), 25)
        self.assertEqual(sorted(r.request_id for r in logs.records), sorted(ids))

        for _, headers, body in responses:
            self.assertIn(headers["x-request-id"].encode(), body)

    def test_nunca_se_reutiliza_el_id_que_manda_el_cliente(self):
        _, headers, _ = get("/health", headers=[("X-Request-ID", "forjado\nINYECCION nivel=CRITICAL")])

        self.assertNotIn("forjado", headers["x-request-id"])
        self.assertEqual(uuid.UUID(headers["x-request-id"]).version, 4)

    def test_el_contextvar_vuelve_a_su_valor_al_terminar(self):
        get("/health")

        self.assertEqual(eh.current_request_id(), "-")

    def test_cors_en_el_500_y_la_cabecera_es_legible_desde_el_navegador(self):
        with self.assertLogs("app", level="ERROR"):
            status, headers, _ = get("/__a10/boom", origin=ORIGIN)

        self.assertEqual(status, 500)
        self.assertEqual(headers["access-control-allow-origin"], ORIGIN)
        self.assertEqual(headers["access-control-allow-credentials"], "true")
        self.assertIn("X-Request-ID", headers["access-control-expose-headers"])

    def test_origen_no_permitido_no_recibe_cors_en_el_500(self):
        with self.assertLogs("app", level="ERROR"):
            _, headers, _ = get("/__a10/boom", origin="https://evil.example")

        self.assertNotIn("access-control-allow-origin", headers)


# ---------------------------------------------------------------------------
# 5) Piezas internas
# ---------------------------------------------------------------------------
class Internals(unittest.TestCase):
    def test_no_se_atrapa_baseexception(self):
        async def exits(scope, receive, send):
            raise SystemExit(3)

        middleware = eh.UnhandledErrorMiddleware(exits)

        with self.assertRaises(SystemExit):
            asyncio.run(middleware({"type": "http", "method": "GET", "path": "/"}, None, None))

    def test_cancelacion_sigue_su_curso(self):
        async def cancelled(scope, receive, send):
            raise asyncio.CancelledError()

        middleware = eh.UnhandledErrorMiddleware(cancelled)

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(middleware({"type": "http", "method": "GET", "path": "/"}, None, None))

    def test_handler_de_respaldo_responde_lo_mismo(self):
        import json

        request_ = mock.Mock()
        request_.scope = {"method": "GET", "path": "/x", "request_id": "abc"}

        with self.assertLogs("app", level="ERROR"):
            response = asyncio.run(eh.unhandled_exception_handler(request_, RuntimeError(secret_text())))

        self.assertEqual(response.status_code, 500)
        self.assertEqual(json.loads(response.body), {"detail": eh.MSG_INTERNAL_ERROR, "request_id": "abc"})
        self.assertEqual(response.headers["x-request-id"], "abc")

    def test_configure_logging_es_idempotente(self):
        eh.configure_logging()
        eh.configure_logging()

        handlers = [h for h in logging.getLogger("app").handlers if getattr(h, "_a10", False)]

        self.assertEqual(len(handlers), 1)

    def test_registros_fuera_de_una_peticion_llevan_guion(self):
        with self.assertLogs("app", level="INFO") as logs:
            logging.getLogger("app.x").info("sin peticion")

        self.assertEqual(logs.records[0].request_id, "-")

    def test_orden_de_middlewares(self):
        names = [m.cls.__name__ for m in app.user_middleware]

        # el primero es el mas externo
        self.assertEqual(names[:2], ["SecurityHeadersMiddleware", "RequestIdMiddleware"])   # A-14 va por fuera
        self.assertLess(names.index("CORSMiddleware"), names.index("UnhandledErrorMiddleware"))
        self.assertLess(names.index("UnhandledErrorMiddleware"), names.index("BodySizeLimitMiddleware"))

    def test_main_no_expone_detalles_de_la_configuracion_de_errores(self):
        self.assertFalse(hasattr(eh, "SHOW_INTERNAL_ERRORS"))


# ---------------------------------------------------------------------------
# 6) Guardia de regresion sobre el codigo fuente
# ---------------------------------------------------------------------------
class SourceGuard(unittest.TestCase):
    APP = Path(__file__).resolve().parent.parent / "app"

    def sources(self):
        for path in sorted(self.APP.rglob("*.py")):
            yield path, path.read_text(encoding="utf-8")

    def test_ningun_detail_devuelve_la_excepcion(self):
        pattern = re.compile(r"detail\s*=\s*(str\(|repr\(|f?[\"'][^\"'\n]*\{(e|exc|err|error)\b)")

        offenders = [
            f"{path.name}:{n}"
            for path, text in self.sources()
            for n, line in enumerate(text.splitlines(), 1)
            if pattern.search(line)
        ]

        self.assertEqual(offenders, [])

    def test_no_hay_print_de_errores_ni_traceback_en_respuestas(self):
        pattern = re.compile(r"print\(|traceback\.format|format_exc")

        offenders = [
            f"{path.name}:{n}"
            for path, text in self.sources()
            for n, line in enumerate(text.splitlines(), 1)
            if pattern.search(line)
        ]

        self.assertEqual(offenders, [])

    def test_ningun_except_exception_devuelve_el_error_al_cliente(self):
        # Los `except Exception as error` que quedan solo pueden usar `error` para registrar.
        pattern = re.compile(r"except Exception as (\w+):")

        for path, text in self.sources():
            lines = text.splitlines()

            for n, line in enumerate(lines):
                match = pattern.search(line)

                if not match:
                    continue

                name = match.group(1)
                indent = len(line) - len(line.lstrip())
                block = []

                for follow in lines[n + 1:]:
                    if follow.strip() and len(follow) - len(follow.lstrip()) <= indent:
                        break

                    block.append(follow)

                for text_line in block:
                    for use in re.finditer(rf"\b{name}\b", text_line):
                        context = text_line.strip()
                        self.assertTrue(
                            "exc_info" in context or "type(" in context or "chunk_error_message" in context
                            or "log_unhandled" in context or "isinstance" in context or "raise" in context
                            or "audit_operation_error" in context or "AuditAction" in context,  # A-16: solo el estado HTTP
                            f"{path.name}:{n + 1}: usa `{name}` en `{context}`",
                        )


if __name__ == "__main__":
    unittest.main()
