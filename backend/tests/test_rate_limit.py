"""A-15: limite de frecuencia de la API.

Dos niveles: (1) el limitador y su politica, con reloj falso (sin esperas reales), y (2) la app ASGI real
con las rutas verdaderas y sus servicios sustituidos por contadores, para comprobar que el 429 sale
ANTES del trabajo caro (BigQuery, FTP, Pillow, parseo de archivos).

    python -m unittest discover -s tests -v
"""

import asyncio
import os
import re
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from pydantic import ValidationError
    from starlette.requests import Request

    from app.main import app
    from app.routes import catalogs as catalogs_routes
    from app.routes import images as images_routes
    from app.services import auth_service as auth_mod
    from app.utils import rate_limit as rl
    from app.utils.auth import get_current_user
    from app.utils.cache import user_cache
    from app.utils.rate_limited import enforce_rate_limit

ORIGIN = "http://localhost:3000"
USER = {"usuario_id": "11111111-1111-1111-1111-111111111111", "email": "ana@grupogranauto.mx", "nombre": "Ana",
        "is_super_admin": True, "roles": []}
OTHER = {**USER, "usuario_id": "22222222-2222-2222-2222-222222222222"}
CT = "text/csv"


def api_routes():
    """(ruta, dependencias del include) de cada ruta de la API. FastAPI reciente agrupa los routers
    incluidos en `_IncludedRouter`; se recorre su router original (el path ya lleva el prefijo)."""

    for route in app.routes:
        if type(route).__name__ == "_IncludedRouter":
            deps = [d.dependency for d in route.include_context.dependencies]

            for inner in route.original_router.routes:
                yield inner, deps
        elif hasattr(route, "dependant"):
            yield route, [d.call for d in route.dependant.dependencies]


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


# ---------------------------------------------------------------------------
# 1) Limitador
# ---------------------------------------------------------------------------
class LimiterBehavior(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.limiter = rl.SlidingWindowLimiter(clock=self.clock, max_keys=1000)

    def test_n_permitidas_y_la_n_mas_1_es_rechazada(self):
        results = [self.limiter.hit("k", 5, 60).allowed for _ in range(6)]

        self.assertEqual(results, [True] * 5 + [False])

    def test_vuelve_a_permitir_despues_de_la_ventana(self):
        for _ in range(5):
            self.limiter.hit("k", 5, 60)

        self.assertFalse(self.limiter.hit("k", 5, 60).allowed)

        self.clock.advance(60.001)

        self.assertTrue(self.limiter.hit("k", 5, 60).allowed)

    def test_ventana_deslizante_exacta_no_de_bloque_fijo(self):
        # Marcas en t=0, 10, 20, 30, 40; la ventana de 50 s libera UNA a la vez.
        for _ in range(5):
            self.limiter.hit("k", 5, 50)
            self.clock.advance(10)                       # ahora t=50

        self.assertTrue(self.limiter.hit("k", 5, 50).allowed)   # sale la de t=0
        self.assertFalse(self.limiter.hit("k", 5, 50).allowed)  # la de t=10 aun no sale

    def test_retry_after_es_el_tiempo_real_que_falta(self):
        self.limiter.hit("k", 2, 300)          # t=1000
        self.clock.advance(10)
        self.limiter.hit("k", 2, 300)          # t=1010
        self.clock.advance(10)                 # t=1020

        decision = self.limiter.hit("k", 2, 300)

        self.assertFalse(decision.allowed)
        self.assertAlmostEqual(decision.retry_after, 280.0)     # 1000 + 300 - 1020

        self.clock.advance(279)
        self.assertAlmostEqual(self.limiter.hit("k", 2, 300).retry_after, 1.0)

        self.clock.advance(1.01)
        self.assertTrue(self.limiter.hit("k", 2, 300).allowed)

    def test_usuarios_distintos_y_categorias_distintas_no_se_afectan(self):
        for _ in range(3):
            self.limiter.hit("EXPORT:a", 3, 60)

        self.assertFalse(self.limiter.hit("EXPORT:a", 3, 60).allowed)
        self.assertTrue(self.limiter.hit("EXPORT:b", 3, 60).allowed)     # otro usuario
        self.assertTrue(self.limiter.hit("READ:a", 3, 60).allowed)       # otra categoria

    def test_solo_el_primer_rechazo_se_marca_para_loguear(self):
        for _ in range(2):
            self.limiter.hit("k", 2, 60)

        flags = [self.limiter.hit("k", 2, 60).first_rejection for _ in range(4)]

        self.assertEqual(flags, [True, False, False, False])

        self.clock.advance(61)
        self.limiter.hit("k", 2, 60)
        self.limiter.hit("k", 2, 60)

        self.assertTrue(self.limiter.hit("k", 2, 60).first_rejection)    # rearma tras volver a permitir

    def test_concurrencia_no_pasan_mas_de_n(self):
        allowed = []
        barrier = threading.Barrier(64)

        def worker():
            barrier.wait()
            allowed.append(self.limiter.hit("k", 10, 60).allowed)

        threads = [threading.Thread(target=worker) for _ in range(64)]

        for t in threads:
            t.start()

        for t in threads:
            t.join()

        self.assertEqual(sum(allowed), 10)
        self.assertEqual(len(allowed), 64)

    def test_usa_un_reloj_monotonico(self):
        import time

        self.assertIs(rl.SlidingWindowLimiter()._clock, time.monotonic)


class LimiterMemory(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()

    def test_se_limpian_los_cubos_vencidos(self):
        limiter = rl.SlidingWindowLimiter(clock=self.clock, max_keys=100_000)

        for i in range(5000):
            limiter.hit(f"user:{i}", 5, 10)

        self.assertEqual(len(limiter), 5000)

        self.clock.advance(11)
        limiter.purge()

        self.assertEqual(len(limiter), 0)

    def test_la_purga_ocurre_sola_al_crear_cubos_nuevos(self):
        limiter = rl.SlidingWindowLimiter(clock=self.clock, max_keys=100_000)

        for i in range(1000):
            limiter.hit(f"old:{i}", 5, 10)

        self.clock.advance(11)

        for i in range(rl.SlidingWindowLimiter.PURGE_EVERY_N_NEW_KEYS):
            limiter.hit(f"new:{i}", 5, 10)

        self.assertLess(len(limiter), 1000 + rl.SlidingWindowLimiter.PURGE_EVERY_N_NEW_KEYS)
        self.assertFalse(any(k.startswith("old:") for k in limiter._buckets))

    def test_tope_de_claves_con_cubos_activos(self):
        limiter = rl.SlidingWindowLimiter(clock=self.clock, max_keys=500)

        for i in range(5000):
            limiter.hit(f"ip:{i}", 5, 3600)       # todos activos: nada vence

        self.assertLessEqual(len(limiter), 500)

    def test_un_cubo_nunca_guarda_mas_marcas_que_su_limite(self):
        limiter = rl.SlidingWindowLimiter(clock=self.clock)

        for _ in range(10_000):
            limiter.hit("k", 20, 60)

        self.assertEqual(len(limiter._buckets["k"].hits), 20)

    def test_los_fallos_de_autenticacion_tampoco_crecen_sin_limite(self):
        limiter = rl.SlidingWindowLimiter(clock=self.clock)

        for _ in range(rl.MAX_REQUESTS + 500):
            limiter.record("AUTH_FAILURES:1.2.3.4", 60)

        self.assertLessEqual(len(limiter._buckets["AUTH_FAILURES:1.2.3.4"].hits), rl.MAX_REQUESTS)


# ---------------------------------------------------------------------------
# 2) Configuracion
# ---------------------------------------------------------------------------
class SettingsValidation(unittest.TestCase):
    def make(self, **values):
        return rl.RateLimitSettings(_env_file=None, **values)

    def test_valores_por_defecto_validos(self):
        settings = self.make()

        for category in rl.Category:
            policy = settings.policy(category)

            self.assertGreaterEqual(policy.requests, 1)
            self.assertGreaterEqual(policy.window, 1)

    def test_invalidos_impiden_arrancar(self):
        for name in ("rate_limit_read_requests", "rate_limit_export_window_seconds", "rate_limit_import_requests"):
            for value in (0, -1, rl.MAX_REQUESTS * 100 + 1, rl.MAX_WINDOW_SECONDS + 1):
                with self.subTest(name=name, value=value), self.assertRaises(ValidationError):
                    self.make(**{name: value})

    def test_variable_de_entorno_no_numerica_impide_arrancar(self):
        for raw in ("abc", "", "1.5x", "-3", "0"):
            with self.subTest(raw=raw), mock.patch.dict(os.environ, {"RATE_LIMIT_EXPORT_REQUESTS": raw}):
                with self.assertRaises(ValidationError):
                    rl.RateLimitSettings(_env_file=None)

    def test_variable_de_entorno_valida(self):
        with mock.patch.dict(os.environ, {"RATE_LIMIT_EXPORT_REQUESTS": "9", "RATE_LIMIT_EXPORT_WINDOW_SECONDS": "120"}):
            policy = rl.RateLimitSettings(_env_file=None).policy(rl.Category.EXPORT)

        self.assertEqual((policy.requests, policy.window), (9, 120.0))

    def test_saltos_de_proxy_y_tope_de_claves_acotados(self):
        for name, value in (("rate_limit_trusted_proxy_hops", -1), ("rate_limit_trusted_proxy_hops", 99),
                            ("rate_limit_max_keys", 1), ("rate_limit_max_keys", 10**9)):
            with self.subTest(name=name, value=value), self.assertRaises(ValidationError):
                self.make(**{name: value})

    def test_no_se_puede_desactivar_en_produccion(self):
        with mock.patch.object(rl.settings, "environment", "production"):
            with self.assertRaises(ValidationError):
                self.make(rate_limit_enabled=False)

            self.make(rate_limit_enabled=True)       # activado si se puede

    def test_desactivar_solo_en_desarrollo(self):
        self.assertFalse(self.make(rate_limit_enabled=False).rate_limit_enabled)

    def test_defaults_por_categoria_son_los_documentados(self):
        s = self.make()
        got = {c.value: (s.policy(c).requests, int(s.policy(c).window)) for c in rl.Category}

        self.assertEqual(got, {
            "READ": (120, 60), "EXPENSIVE_READ": (90, 60), "WRITE": (60, 60), "DDL": (10, 600),
            "EXPORT": (6, 300), "IMPORT": (10, 600), "UPLOAD": (30, 300), "IMAGE_CHECK": (300, 60),
            "ADMIN": (30, 60), "FTP_TEST": (3, 600), "AUTH_FAILURES": (60, 60),
        })


# ---------------------------------------------------------------------------
# 3) Categorias e identidad
# ---------------------------------------------------------------------------
class Categories(unittest.TestCase):
    def test_categoria_por_plantilla_no_por_url_cruda(self):
        self.assertEqual(rl.categorize("GET", "/catalogs/{catalog_id}/export"), rl.Category.EXPORT)
        self.assertEqual(rl.categorize("GET", "/catalogs/{catalog_id}/records"), rl.Category.EXPENSIVE_READ)
        self.assertEqual(rl.categorize("GET", "/catalogs/{catalog_id}/records/distinct"), rl.Category.EXPENSIVE_READ)
        self.assertEqual(rl.categorize("POST", "/catalogs/preview-file"), rl.Category.IMPORT)

    def test_por_defecto_get_es_read_y_el_resto_write(self):
        self.assertEqual(rl.categorize("GET", "/lo/que/sea"), rl.Category.READ)
        self.assertEqual(rl.categorize("HEAD", None), rl.Category.READ)
        self.assertEqual(rl.categorize("POST", "/lo/que/sea"), rl.Category.WRITE)
        self.assertEqual(rl.categorize("DELETE", "/catalogs/{catalog_id}"), rl.Category.WRITE)

    def test_se_encuentran_las_rutas_de_la_api(self):
        # Protege a las demas pruebas de esta clase de quedar vacias si FastAPI cambia su estructura.
        paths = {route.path for route, _ in api_routes()}

        self.assertGreater(len(paths), 30)
        self.assertIn("/catalogs/{catalog_id}/export", paths)
        self.assertIn("/images/catalogs/{catalog_id}/records/{registro_id}", paths)

    def test_todas_las_rutas_autenticadas_llevan_la_dependencia(self):
        public = {"/", "/health"}
        missing = [
            route.path
            for route, deps in api_routes()
            if route.path not in public and enforce_rate_limit not in deps
        ]

        self.assertEqual(missing, [])

    def test_health_y_raiz_no_llevan_la_dependencia(self):
        by_path = {route.path: deps for route, deps in api_routes()}

        self.assertNotIn(enforce_rate_limit, by_path["/health"])
        self.assertNotIn(enforce_rate_limit, by_path["/"])

    def test_las_rutas_caras_estan_clasificadas_explicitamente(self):
        pattern = re.compile(r"export|import|preview-file|distinct|create-table|ftp-test|/records$|/images/|exists")
        unclassified = []

        for route, _ in api_routes():
            for method in route.methods - {"HEAD", "OPTIONS"}:
                if not pattern.search(route.path) or (method, route.path) in rl.POLICY_TABLE:
                    continue

                if route.path.endswith("/records") and method == "POST":
                    continue                       # alta de un registro: WRITE por defecto

                unclassified.append((method, route.path))

        self.assertEqual(unclassified, [])

    def test_las_rutas_solo_super_admin_estan_en_admin(self):
        admin_paths = {
            (m, route.path)
            for route, _ in api_routes()
            for m in route.methods
            if route.path.startswith(("/admin", "/users")) and m != "HEAD"
        }

        self.assertTrue(admin_paths)
        self.assertEqual([k for k in admin_paths if rl.POLICY_TABLE.get(k) is not rl.Category.ADMIN], [])

    def test_no_hay_entradas_viejas_en_la_tabla(self):
        real = {(m, route.path) for route, _ in api_routes() for m in route.methods}

        self.assertEqual([k for k in rl.POLICY_TABLE if k not in real], [])


class ClientIp(unittest.TestCase):
    def request(self, peer="10.0.0.1", xff=None):
        headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []

        return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (peer, 5555)})

    def test_por_defecto_xff_se_ignora(self):
        self.assertEqual(rl.client_ip(self.request(xff="1.2.3.4"), hops=0), "10.0.0.1")
        self.assertEqual(rl.client_ip(self.request(xff="1.2.3.4, 5.6.7.8"), hops=0), "10.0.0.1")

    def test_con_un_proxy_de_confianza_se_toma_el_valor_de_la_derecha(self):
        self.assertEqual(rl.client_ip(self.request(xff="9.9.9.9, 203.0.113.7"), hops=1), "203.0.113.7")

    def test_lo_que_escribe_el_cliente_queda_a_la_izquierda_y_no_cuenta(self):
        a = rl.client_ip(self.request(xff="1.1.1.1, 203.0.113.7"), hops=1)
        b = rl.client_ip(self.request(xff="2.2.2.2, 3.3.3.3, 203.0.113.7"), hops=1)

        self.assertEqual(a, b)

    def test_dos_saltos(self):
        self.assertEqual(rl.client_ip(self.request(xff="8.8.8.8, 203.0.113.7, 10.1.1.1"), hops=2), "203.0.113.7")

    def test_cabecera_corta_o_invalida_vuelve_a_la_ip_del_socket(self):
        self.assertEqual(rl.client_ip(self.request(), hops=1), "10.0.0.1")
        self.assertEqual(rl.client_ip(self.request(xff="1.1.1.1"), hops=2), "10.0.0.1")
        self.assertEqual(rl.client_ip(self.request(xff="no-es-ip"), hops=1), "10.0.0.1")
        self.assertEqual(rl.client_ip(self.request(xff="1.1.1.1, \"><script>"), hops=1), "10.0.0.1")

    def test_sin_cliente(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})

        self.assertEqual(rl.client_ip(request, hops=0), "unknown")


class TooManyRequestsException(unittest.TestCase):
    def test_retry_after_se_redondea_hacia_arriba_y_nunca_es_cero(self):
        for seconds, expected in ((0.2, "1"), (1.0, "1"), (2.01, "3"), (280.0, "280"), (0.0, "1")):
            with self.subTest(seconds=seconds):
                self.assertEqual(rl.TooManyRequests(seconds).headers["Retry-After"], expected)

    def test_mensaje_generico(self):
        error = rl.TooManyRequests(5)

        self.assertEqual((error.status_code, error.detail), (429, rl.MSG_TOO_MANY_REQUESTS))


# ---------------------------------------------------------------------------
# 4) App ASGI real
# ---------------------------------------------------------------------------
async def arequest(method, path, headers=(), query="", body=b"", origin=None, peer="127.0.0.1"):
    request_headers = [(k.lower().encode(), v.encode()) for k, v in headers]

    if origin:
        request_headers.append((b"origin", origin.encode()))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": query.encode(), "headers": request_headers,
        "scheme": "http", "server": ("test", 80), "client": (peer, 1), "root_path": "",
    }
    chunks = [body]
    sent = []

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(), "more_body": False}

        await asyncio.sleep(3600)

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")
    data = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")

    return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}, data


def call(*args, **kwargs):
    return asyncio.run(arequest(*args, **kwargs))


def multipart(filename="a.csv", extra=None):
    parts = []

    for name, value in (extra or {}).items():
        parts.append(f'--xyz\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n')

    parts.append(f'--xyz\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: {CT}\r\n\r\nA,B\r\n1,2\r\n')
    parts.append("--xyz--\r\n")

    return ("content-type", "multipart/form-data; boundary=xyz"), "".join(parts).encode()


class AppBase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.user = dict(USER)
        app.dependency_overrides[get_current_user] = lambda: self.user

        for patcher in (
            mock.patch.object(rl.rate_limiter, "_clock", self.clock),
            mock.patch.object(rl.limits, "rate_limit_enabled", True),
            mock.patch.object(rl.limits, "rate_limit_trusted_proxy_hops", 0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        rl.rate_limiter.reset()
        user_cache.clear()
        self.addCleanup(app.dependency_overrides.clear)
        self.addCleanup(rl.rate_limiter.reset)

    def set_limit(self, category, requests, window=60):
        name = category.value.lower()

        for attr, value in ((f"rate_limit_{name}_requests", requests), (f"rate_limit_{name}_window_seconds", window)):
            patcher = mock.patch.object(rl.limits, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def work_counter(self, owner, attribute):
        """Sustituye el trabajo caro por un contador que corta con 404; permite ver si se ejecuto."""

        calls = []

        def work(*a, **k):
            calls.append(1)
            raise HTTPException(status_code=404, detail="detalle de prueba")

        patcher = mock.patch.object(owner, attribute, side_effect=work)
        patcher.start()
        self.addCleanup(patcher.stop)

        return calls


class RateLimitOnRealRoutes(AppBase):
    def test_export_se_bloquea_antes_de_consultar_bigquery(self):
        self.set_limit(rl.Category.EXPORT, 2, 300)
        work = self.work_counter(catalogs_routes.catalog_service, "get_catalog")

        statuses = [call("GET", "/catalogs/c1/export", origin=ORIGIN)[0] for _ in range(4)]

        self.assertEqual(statuses, [404, 404, 429, 429])
        self.assertEqual(len(work), 2, "el 429 no debe llegar a la consulta")

    def test_429_estructura_headers_cors_request_id_y_cabeceras_de_seguridad(self):
        self.set_limit(rl.Category.EXPORT, 1, 300)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")
        call("GET", "/catalogs/c1/export")
        self.clock.advance(100)

        with self.assertLogs("app", level="WARNING"):
            status, headers, body = call("GET", "/catalogs/c1/export", origin=ORIGIN)

        self.assertEqual(status, 429)
        self.assertEqual(headers["retry-after"], "200")                       # 300 - 100
        self.assertEqual(headers["access-control-allow-origin"], ORIGIN)       # CORS
        self.assertRegex(headers["x-request-id"], r"^[0-9a-f-]{36}$")          # A-10
        self.assertEqual(headers["x-content-type-options"], "nosniff")         # A-14
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertIn("content-security-policy", headers)

        text = body.decode()

        self.assertEqual(text, '{"detail":"%s"}' % rl.MSG_TOO_MANY_REQUESTS)
        for private in (USER["usuario_id"], "EXPORT", "127.0.0.1", "bucket", "ventana", "token"):
            self.assertNotIn(private, text)

    def test_retry_after_baja_con_el_tiempo(self):
        self.set_limit(rl.Category.EXPORT, 1, 60)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")
        call("GET", "/catalogs/c1/export")

        with self.assertLogs("app", level="WARNING"):
            first = int(call("GET", "/catalogs/c1/export")[1]["retry-after"])

        self.clock.advance(40)
        second = int(call("GET", "/catalogs/c1/export")[1]["retry-after"])

        self.assertEqual((first, second), (60, 20))

        self.clock.advance(20.5)
        self.assertEqual(call("GET", "/catalogs/c1/export")[0], 404)       # de nuevo permitido

    def test_preview_e_import_se_bloquean_antes_de_leer_o_parsear_el_archivo(self):
        self.set_limit(rl.Category.IMPORT, 2, 600)
        reads = self.work_counter(catalogs_routes, "read_import_upload")
        org_lookup = self.work_counter(catalogs_routes.catalog_service, "get_catalog_organization_id")
        header, body = multipart(extra={"organization_id": "o1"})
        header2, body2 = multipart()

        results = [
            call("POST", "/catalogs/preview-file", headers=[header], body=body)[0],          # IMPORT 1
            call("POST", "/catalogs/c1/import-records", headers=[header2], body=body2)[0],   # IMPORT 2 (mismo cubo)
        ]

        with self.assertLogs("app", level="WARNING"):
            results.append(call("POST", "/catalogs/preview-file", headers=[header], body=body)[0])
            results.append(call("POST", "/catalogs/c9/import-records", headers=[header2], body=body2)[0])

        self.assertEqual(results, [404, 404, 429, 429])      # 404 = el trabajo (sustituido) se ejecuto
        self.assertEqual((len(reads), len(org_lookup)), (1, 1), "nada se lee ni parsea tras el 429")

    def test_import_file_comparte_el_cubo_de_importacion(self):
        self.set_limit(rl.Category.IMPORT, 1, 600)
        self.work_counter(catalogs_routes, "read_import_upload")
        header, body = multipart(extra={"organization_id": "o1", "nombre": "n", "tabla_bigquery": "t"})

        self.assertEqual(call("POST", "/catalogs/import-file", headers=[header], body=body)[0], 404)

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(call("POST", "/catalogs/import-file", headers=[header], body=body)[0], 429)

    def test_upload_de_imagen_se_bloquea_antes_de_ftp_y_pillow(self):
        self.set_limit(rl.Category.UPLOAD, 2, 300)
        work = self.work_counter(images_routes.catalog_service, "get_catalog")
        ftp = mock.patch.object(images_routes.ftp_service, "connect", side_effect=AssertionError("no debe conectar al FTP"))
        pillow = mock.patch.object(images_routes, "process_uploaded_image", side_effect=AssertionError("no debe procesar"))
        ftp.start(); pillow.start()
        self.addCleanup(ftp.stop); self.addCleanup(pillow.stop)
        header, body = multipart("a.png", extra={"field_name": "FOTO"})

        with self.assertLogs("app", level="WARNING"):
            statuses = [
                call("POST", f"/images/catalogs/c1/records/{record}", headers=[header], body=body)[0]
                for record in ("r1", "r2", "r3", "r4")                 # ids distintos: mismo cubo
            ]

        self.assertEqual(statuses, [404, 404, 429, 429])
        self.assertEqual(len(work), 2)

    def test_exists_y_ftp_test_tienen_su_propio_cubo(self):
        self.set_limit(rl.Category.FTP_TEST, 1, 600)
        ftp_calls = []
        patcher = mock.patch.object(images_routes.ftp_service, "list_photos_root", side_effect=lambda: ftp_calls.append(1) or [])
        patcher.start(); self.addCleanup(patcher.stop)

        self.assertEqual(call("GET", "/images/ftp-test")[0], 200)

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(call("GET", "/images/ftp-test")[0], 429)

        self.assertEqual(len(ftp_calls), 1)
        self.work_counter(images_routes.catalog_service, "get_catalog")
        self.assertEqual(call("GET", "/images/catalogs/c1/records/r1/exists", query="field_name=F")[0], 404)   # otro cubo

    def test_cambiar_query_o_ids_no_evade_el_limite(self):
        self.set_limit(rl.Category.EXPENSIVE_READ, 3, 60)
        work = self.work_counter(catalogs_routes.catalog_service, "get_catalog_organization_id")
        variants = [
            ("/catalogs/c1/records", "page=1"),
            ("/catalogs/c2/records", "search=a&limit=10"),
            ("/catalogs/c3/records/distinct", "field=X"),
            ("/catalogs/c4/records", "offset=50&filters=%5B%5D"),
            ("/catalogs/c5/records", "search=zzz"),
        ]

        with self.assertLogs("app", level="WARNING"):
            statuses = [call("GET", path, query=query)[0] for path, query in variants]

        self.assertEqual(statuses, [404, 404, 404, 429, 429])
        self.assertEqual(len(work), 3)

    def test_ids_distintos_no_crean_cubos_infinitos(self):
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")

        for i in range(200):
            call("GET", f"/catalogs/c{i}/schema")

        self.assertEqual([k for k in rl.rate_limiter._buckets if k.startswith("READ:")], [f"READ:{USER['usuario_id']}"])

    def test_agotar_export_no_afecta_a_las_lecturas_normales(self):
        self.set_limit(rl.Category.EXPORT, 1, 300)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")
        call("GET", "/catalogs/c1/export")

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(call("GET", "/catalogs/c1/export")[0], 429)

        for path in ("/catalogs/c1/schema", "/organizations", "/auth/me"):
            self.assertNotEqual(call("GET", path)[0], 429, path)

    def test_otro_usuario_sigue_funcionando(self):
        self.set_limit(rl.Category.EXPORT, 1, 300)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")
        call("GET", "/catalogs/c1/export")

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(call("GET", "/catalogs/c1/export")[0], 429)

        self.user = dict(OTHER)

        self.assertEqual(call("GET", "/catalogs/c1/export")[0], 404)

    def test_super_admin_tambien_tiene_limite(self):
        self.assertTrue(self.user["is_super_admin"])
        self.set_limit(rl.Category.EXPORT, 1, 300)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")
        call("GET", "/catalogs/c1/export")

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(call("GET", "/catalogs/c1/export")[0], 429)

    def test_concurrencia_en_la_app_no_pasan_mas_de_n(self):
        self.set_limit(rl.Category.EXPORT, 5, 300)
        work = self.work_counter(catalogs_routes.catalog_service, "get_catalog")

        async def burst():
            return await asyncio.gather(*[arequest("GET", "/catalogs/c1/export") for _ in range(30)])

        with self.assertLogs("app", level="WARNING"):
            results = asyncio.run(burst())

        statuses = [r[0] for r in results]

        self.assertEqual(statuses.count(404), 5)
        self.assertEqual(statuses.count(429), 25)
        self.assertEqual(len(work), 5)

    def test_preflight_cors_no_consume_cuota(self):
        self.set_limit(rl.Category.EXPORT, 1, 300)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")

        for _ in range(10):
            status, headers, _ = call(
                "OPTIONS", "/catalogs/c1/export", origin=ORIGIN,
                headers=[("access-control-request-method", "GET"), ("access-control-request-headers", "authorization")])

            self.assertEqual(status, 200)

        self.assertEqual(call("GET", "/catalogs/c1/export")[0], 404)      # la unica del cubo sigue disponible

    def test_health_y_raiz_no_tienen_limite(self):
        for category in rl.Category:
            if category is not rl.Category.AUTH_FAILURES:
                self.set_limit(category, 1, 600)

        for path in ("/health", "/"):
            self.assertEqual({call("GET", path)[0] for _ in range(20)}, {200}, path)

    def test_se_puede_desactivar_solo_en_desarrollo(self):
        self.set_limit(rl.Category.EXPORT, 1, 300)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")

        with mock.patch.object(rl.limits, "rate_limit_enabled", False):
            self.assertEqual({call("GET", "/catalogs/c1/export")[0] for _ in range(5)}, {404})

    def test_el_429_se_loguea_una_vez_y_sin_datos_personales(self):
        self.set_limit(rl.Category.EXPORT, 1, 300)
        self.work_counter(catalogs_routes.catalog_service, "get_catalog")
        call("GET", "/catalogs/c1/export")

        with self.assertLogs("app", level="WARNING") as logs:
            for _ in range(5):
                call("GET", "/catalogs/c1/export", headers=[("Authorization", "Bearer TOKEN-SECRETO")])

        records = [r for r in logs.records if "Limite de frecuencia" in r.getMessage()]

        self.assertEqual(len(records), 1)

        message = records[0].getMessage()

        self.assertEqual(records[0].levelname, "WARNING")
        self.assertIn("categoria=EXPORT", message)
        self.assertIn("/catalogs/{catalog_id}/export", message)
        self.assertRegex(message, r"id=[0-9a-f]{10}$")
        for private in (USER["usuario_id"], USER["email"], "TOKEN-SECRETO", "127.0.0.1"):
            self.assertNotIn(private, message)

    def test_la_dependencia_no_toca_bigquery_ni_red(self):
        # El limitador solo usa memoria: ni siquiera existe cliente de BigQuery en el camino.
        from app.services.bigquery_service import bigquery_service

        self.work_counter(catalogs_routes.catalog_service, "get_catalog")

        with mock.patch.object(bigquery_service, "client", side_effect=AssertionError("BigQuery")) as client:
            call("GET", "/catalogs/c1/schema")

        client.assert_not_called()


class NormalUse(AppBase):
    """Con los limites por defecto, la navegacion normal no produce 429."""

    def request(self, template, method="GET"):
        scope_request = Request({"type": "http", "method": method, "path": template, "headers": [],
                                 "route": SimpleNamespace(path=template)})
        rl.check_user_rate_limit(scope_request, self.user)

    def page_view(self):
        for template in ("/organizations", "/catalogs", "/catalogs/{catalog_id}/schema"):
            self.request(template)

        self.request("/catalogs/{catalog_id}/records")

        for _ in range(50):                                   # una comprobacion de imagen por fila
            self.request("/images/catalogs/{catalog_id}/records/{registro_id}/exists")

    def test_cinco_paginas_en_un_minuto_con_50_imagenes_cada_una(self):
        for _ in range(5):
            self.page_view()
            self.clock.advance(5)

    def test_escribir_en_el_buscador_y_cambiar_filtros(self):
        for _ in range(40):                                   # ~1 peticion cada 1,5 s durante un minuto
            self.request("/catalogs/{catalog_id}/records")
            self.clock.advance(1.5)

        for _ in range(10):
            self.request("/catalogs/{catalog_id}/records/distinct")
            self.clock.advance(1)

    def test_un_analista_exporta_varias_veces_y_edita(self):
        for _ in range(5):
            self.request("/catalogs/{catalog_id}/export")
            self.clock.advance(20)

        for _ in range(30):
            self.request("/catalogs/{catalog_id}/records/{registro_id}", "PUT")
            self.clock.advance(1)

    def test_el_abuso_si_se_corta(self):
        with self.assertLogs("app", level="WARNING"), self.assertRaises(HTTPException) as ctx:
            for _ in range(7):
                self.request("/catalogs/{catalog_id}/export")

        self.assertEqual(ctx.exception.status_code, 429)


# ---------------------------------------------------------------------------
# 5) Mitigacion previa a la autenticacion (fallos por IP)
# ---------------------------------------------------------------------------
class PreAuthFailures(AppBase):
    GOOD = "good.good.good"

    def setUp(self):
        super().setUp()
        app.dependency_overrides.clear()                        # aqui SI se ejecuta get_current_user
        self.set_limit(rl.Category.AUTH_FAILURES, 3, 60)
        self.verified = []

        def resolve(token):
            self.verified.append(token)

            if token == self.GOOD:
                return dict(USER)

            raise auth_mod.unauthorized()

        for patcher in (
            mock.patch.object(auth_mod.auth_service, "resolve_current_user", side_effect=resolve),
            mock.patch.object(auth_mod.auth_service, "is_token_cached", side_effect=lambda t: t == self.GOOD),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def bad(self, n, **kwargs):
        return call("GET", "/auth/me", headers=[("Authorization", f"Bearer bad{n}.bad.bad")], **kwargs)

    def test_sin_token_y_token_invalido_siguen_siendo_401_con_www_authenticate(self):
        for result in (call("GET", "/auth/me"), self.bad(1)):
            self.assertEqual(result[0], 401)
            self.assertEqual(result[1]["www-authenticate"], "Bearer")

    def test_tras_demasiados_fallos_los_tokens_nuevos_ya_no_se_validan(self):
        self.assertEqual([self.bad(i)[0] for i in range(3)], [401, 401, 401])
        self.assertEqual(len(self.verified), 3)

        with self.assertLogs("app", level="WARNING"):
            status, headers, body = self.bad(99)

        self.assertEqual(status, 429)
        self.assertIn("retry-after", headers)
        self.assertEqual(len(self.verified), 3, "el token nuevo no gasto validacion (criptografia/BigQuery)")
        self.assertNotIn(b"bad99", body)

    def test_un_token_ya_validado_sigue_pasando_aunque_la_ip_este_abusando(self):
        for i in range(3):
            self.bad(i)

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(self.bad(50)[0], 429)

        status, _, body = call("GET", "/auth/me", headers=[("Authorization", f"Bearer {self.GOOD}")])

        self.assertEqual(status, 200)

    def test_cambiar_x_forwarded_for_no_evade_con_cero_saltos(self):
        for i in range(3):
            self.bad(i, peer="203.0.113.9")

        with self.assertLogs("app", level="WARNING"):
            for spoof in ("1.1.1.1", "2.2.2.2", "8.8.8.8, 7.7.7.7"):
                status, _, _ = call(
                    "GET", "/auth/me", peer="203.0.113.9",
                    headers=[("Authorization", "Bearer evade.evade.evade"), ("X-Forwarded-For", spoof)])

                self.assertEqual(status, 429, spoof)

    def test_otra_ip_no_se_ve_afectada(self):
        for i in range(3):
            self.bad(i, peer="203.0.113.9")

        self.assertEqual(self.bad(7, peer="198.51.100.5")[0], 401)

    def test_con_un_proxy_de_confianza_cuenta_la_ip_de_la_derecha(self):
        with mock.patch.object(rl.limits, "rate_limit_trusted_proxy_hops", 1):
            for i in range(3):
                call("GET", "/auth/me", peer="10.0.0.1", headers=[
                    ("Authorization", f"Bearer p{i}.p.p"), ("X-Forwarded-For", f"{i}.{i}.{i}.{i}, 203.0.113.9")])

            with self.assertLogs("app", level="WARNING"):
                status, _, _ = call("GET", "/auth/me", peer="10.0.0.1", headers=[
                    ("Authorization", "Bearer q.q.q"), ("X-Forwarded-For", "5.5.5.5, 203.0.113.9")])

            self.assertEqual(status, 429)       # misma IP de la derecha aunque cambie lo que escribio el cliente

            other = call("GET", "/auth/me", peer="10.0.0.1", headers=[
                ("Authorization", "Bearer r.r.r"), ("X-Forwarded-For", "5.5.5.5, 198.51.100.77")])

            self.assertEqual(other[0], 401)

    def test_el_abuso_previo_a_auth_se_loguea_una_sola_vez_por_ventana(self):
        for i in range(3):
            self.bad(i)

        with self.assertLogs("app", level="WARNING") as logs:
            statuses = [self.bad(100 + i)[0] for i in range(25)]

        records = [r for r in logs.records if "Limite de frecuencia" in r.getMessage()]

        self.assertEqual(set(statuses), {429})
        self.assertEqual(len(records), 1)
        self.assertIn("categoria=AUTH_FAILURES", records[0].getMessage())
        self.assertNotIn("127.0.0.1", records[0].getMessage())

        self.clock.advance(61)                                   # ventana nueva: puede volver a avisar
        for i in range(3):
            self.bad(200 + i)

        with self.assertLogs("app", level="WARNING") as again:
            self.bad(300)

        self.assertEqual(len([r for r in again.records if "Limite de frecuencia" in r.getMessage()]), 1)

    def test_warn_once_tiene_memoria_acotada(self):
        limiter = rl.SlidingWindowLimiter(clock=self.clock, max_keys=200)

        for i in range(5000):
            limiter.warn_once(f"ip:{i}", 3600)

        self.assertLessEqual(len(limiter._warned), 200)

    def test_los_fallos_expiran(self):
        for i in range(3):
            self.bad(i)

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(self.bad(8)[0], 429)

        self.clock.advance(61)

        self.assertEqual(self.bad(9)[0], 401)

    def test_header_mal_formado_cuenta_como_fallo_pero_no_gasta_validacion(self):
        for header in ("Basic abc", "Bearer", "Bearer no-es-jwt"):
            call("GET", "/auth/me", headers=[("Authorization", header)])

        self.assertEqual(self.verified, [])

        with self.assertLogs("app", level="WARNING"):
            self.assertEqual(self.bad(1)[0], 429)

    def test_el_429_previo_conserva_cors_request_id_y_cabeceras(self):
        for i in range(3):
            self.bad(i)

        with self.assertLogs("app", level="WARNING"):
            status, headers, _ = self.bad(9, origin=ORIGIN)

        self.assertEqual(status, 429)
        self.assertEqual(headers["access-control-allow-origin"], ORIGIN)
        self.assertTrue(headers["x-request-id"])
        self.assertEqual(headers["x-content-type-options"], "nosniff")


if __name__ == "__main__":
    unittest.main()
