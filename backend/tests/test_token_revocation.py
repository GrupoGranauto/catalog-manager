"""A-31: revocacion de tokens de Firebase.

Un ID token es un JWT sin estado: firma, exp, aud e iss se validan sin red (A-02, test_auth_security.py). La revocacion de la sesion y la
cuenta deshabilitada o eliminada exigen consultar al proveedor (misma regla que `verify_id_token(check_revoked=True)` del Admin SDK):
rechazo si el usuario no existe, esta deshabilitado o `iat` < `validSince`. Aqui el proveedor se sustituye por un doble (sin red, sin
cuentas reales); el bearer de prueba se arma por concatenacion para no activar el escaner de secretos.

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import logging
import os
import time
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

import requests
from google.auth import exceptions as google_exceptions
from google.oauth2 import id_token as id_token_module

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.routes import health as health_routes
    from app.services import auth_service as auth_mod
    from app.services import token_revocation as rev
    from app.services.auth_service import MSG_AUTH_UNAVAILABLE, MSG_UNAUTHENTICATED, auth_service
    from app.utils import cache
    from app.utils import rate_limit as rl
    from app.utils.auth import get_current_user

from test_authorization import arequest

PROJECT = "base-maestra-gn"
ISSUER = f"https://securetoken.google.com/{PROJECT}"
DOMAIN = "grupogranauto.mx"
# Bearer reconocible, armado por concatenacion (el escaner de secretos A-22 no se debilita).
FAKE_TOKEN = "eyJ" + "hbGciOiJSUzI1NiJ9" + "." + "eyJ" + "zdWIiOiJ1aWQtMSJ9" + "." + "c2lnbmF0dXJl" + "TOKENMARK"


def claims(**overrides):
    now = int(time.time())
    base = {"iss": ISSUER, "aud": PROJECT, "sub": "uid-1", "iat": now - 60, "auth_time": now - 60, "exp": now + 3600,
            "email": f"ana@{DOMAIN}", "email_verified": True, "name": "Ana",
            "firebase": {"sign_in_provider": "google.com"}}
    base.update(overrides)
    return base


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    """Doble del proveedor (Identity Toolkit accounts:lookup)."""

    def __init__(self):
        self.calls = []
        self.record = {"localId": "uid-1"}
        self.users_override = None
        self.error = None
        self.status = 200
        self.raw = None

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if self.error:
            raise self.error
        if self.raw is not None:
            return FakeResponse(self.status, self.raw)
        users = self.users_override if self.users_override is not None else [self.record]
        return FakeResponse(self.status, {"users": users} if users else {"kind": "identitytoolkit#GetAccountInfoResponse"})


def make_checker(session, mode="enforce"):
    settings = rev.RevocationSettings(token_revocation_check=mode)
    return rev.RevocationChecker(settings=settings, session_factory=lambda: session)


class Base(unittest.TestCase):
    def setUp(self):
        cache.user_cache.clear()
        self.addCleanup(cache.user_cache.clear)
        self.session = FakeSession()
        self.checker = make_checker(self.session)
        self.db_calls = []
        self.user_row = {"usuario_id": "u1", "email": f"ana@{DOMAIN}", "nombre": "Ana", "activo": True}
        self.claims = claims()

        def find_user(email):
            self.db_calls.append("find_user")
            return dict(self.user_row) if self.user_row else None

        def get_roles(uid):
            self.db_calls.append("get_roles")
            return [{"organizacion_id": "orgA", "rol": "ADMIN"}]

        patchers = [
            mock.patch.object(auth_mod, "revocation_checker", self.checker),
            mock.patch.object(id_token_module, "verify_firebase_token", lambda *a, **k: dict(self.claims)),
            mock.patch.object(auth_service, "find_user_by_email", find_user),
            mock.patch.object(auth_service, "get_user_roles", get_roles),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def resolve(self, token=FAKE_TOKEN):
        return auth_service.resolve_current_user(token)

    def assertStatus(self, status, token=FAKE_TOKEN):
        with self.assertRaises(HTTPException) as ctx:
            self.resolve(token)
        self.assertEqual(ctx.exception.status_code, status)
        return ctx.exception


class Offline(Base):
    """Sin revocacion (TOKEN_REVOCATION_CHECK=off, por defecto): comportamiento A-02 intacto y SIN consulta al proveedor."""

    def test_por_defecto_esta_apagado_y_no_consulta_al_proveedor(self):
        self.assertEqual(rev.RevocationSettings().token_revocation_check, "off")
        self.checker = make_checker(self.session, "off")
        with mock.patch.object(auth_mod, "revocation_checker", self.checker):
            self.assertEqual(self.resolve()["email"], f"ana@{DOMAIN}")
        self.assertEqual(self.session.calls, [])

    def test_un_valor_invalido_impide_arrancar(self):
        for value in ("on", "true", "ENFORCE ", ""):
            with self.assertRaises(Exception):
                rev.RevocationSettings(token_revocation_check=value)


class Revocation(Base):
    def test_sesion_vigente_se_acepta_y_consulta_una_vez(self):
        self.session.record["validSince"] = str(int(time.time()) - 3600)
        self.assertEqual(self.resolve()["usuario_id"], "u1")
        self.assertEqual(len(self.session.calls), 1)

    def test_la_consulta_va_al_proyecto_con_el_uid_con_timeout_y_sin_token(self):
        self.resolve()
        call = self.session.calls[0]
        self.assertEqual(call["url"], f"https://identitytoolkit.googleapis.com/v1/projects/{PROJECT}/accounts:lookup")
        self.assertEqual(call["json"], {"localId": ["uid-1"]})
        self.assertEqual(call["timeout"], 3.0)
        self.assertNotIn("TOKENMARK", repr(call))

    def test_token_revocado_se_rechaza_con_401_generico_y_sin_io_de_negocio(self):
        self.session.record["validSince"] = str(int(time.time()) - 5)          # revocado DESPUES de emitir (iat = ahora - 60)
        error = self.assertStatus(401)
        self.assertEqual(error.detail, MSG_UNAUTHENTICATED)
        self.assertEqual(error.headers, {"WWW-Authenticate": "Bearer"})
        self.assertEqual(self.db_calls, [], "ni usuarios ni roles: la identidad se rechaza antes de BigQuery")
        for word in ("revoc", "validsince", "disabled", "deshabilit", "firebase"):
            self.assertNotIn(word.lower(), str(error.detail).lower())

    def test_token_emitido_despues_de_la_revocacion_se_acepta(self):
        revoked_at = int(time.time()) - 600
        self.session.record["validSince"] = str(revoked_at)
        self.claims = claims(iat=revoked_at + 120, auth_time=revoked_at + 120)          # nueva autenticacion
        self.assertEqual(self.resolve()["usuario_id"], "u1")

    def test_token_emitido_en_el_mismo_segundo_de_la_revocacion_se_acepta(self):
        now = int(time.time())
        self.session.record["validSince"] = str(now)
        self.claims = claims(iat=now)
        self.assertEqual(self.resolve()["usuario_id"], "u1")

    def test_la_revocacion_no_crea_una_lista_negra_eterna(self):
        revoked_at = int(time.time()) - 30                # el token (iat = ahora - 60) es anterior a la revocacion
        self.session.record["validSince"] = str(revoked_at)
        self.assertStatus(401)
        self.claims = claims(iat=revoked_at + 10)
        self.assertEqual(self.resolve("a.b.c")["usuario_id"], "u1")

    def test_cuenta_deshabilitada_se_rechaza(self):
        self.session.record["disabled"] = True
        self.assertEqual(self.assertStatus(401).detail, MSG_UNAUTHENTICATED)
        self.assertEqual(self.db_calls, [])

    def test_cuenta_eliminada_se_rechaza_y_no_se_crea_el_usuario(self):
        self.session.users_override = []
        self.assertStatus(401)
        self.assertEqual(self.db_calls, [])

    def test_claims_sin_sub_o_sin_iat_se_rechazan(self):
        for bad in ({"sub": ""}, {"iat": None}, {"iat": "1"}, {"iat": True}):
            with self.subTest(bad=bad):
                self.claims = claims(**bad)
                self.assertStatus(401)
        self.assertEqual(self.session.calls, [])

    def test_un_usuario_revocado_que_vuelve_a_entrar_no_arrastra_el_rechazo(self):
        self.session.record["disabled"] = True
        self.assertStatus(401)
        self.session.record["disabled"] = False
        self.assertEqual(self.resolve()["usuario_id"], "u1")


class FailClosed(Base):
    def test_errores_del_proveedor_son_503_y_nunca_acceso(self):
        errors = [
            requests.Timeout("secret-host.internal timeout"),
            requests.ConnectionError("dns secret-host.internal"),
            google_exceptions.DefaultCredentialsError("GOOGLE_APPLICATION_CREDENTIALS secret path"),
            google_exceptions.RefreshError("invalid_grant secret"),
            OSError("secret"),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                self.session.error = error
                exception = self.assertStatus(503)
                self.assertEqual(exception.detail, MSG_AUTH_UNAVAILABLE)
                self.assertNotIn("secret", str(exception.detail))
        self.assertEqual(self.db_calls, [])

    def test_respuestas_no_200_o_ilegibles_son_503(self):
        for status in (400, 401, 403, 429, 500, 503):
            with self.subTest(status=status):
                self.session.status = status
                self.session.raw = {"error": {"message": "PERMISSION_DENIED secret"}}
                self.assertStatus(503)
        self.session.status = 200
        for raw in (ValueError("no json"), [], "x"):
            with self.subTest(raw=repr(raw)):
                self.session.raw = raw
                self.assertStatus(503)

    def test_valid_since_ilegible_es_503(self):
        self.session.record["validSince"] = "no-numero"
        self.assertStatus(503)

    def test_un_fallo_no_se_cachea_y_el_siguiente_intento_reconsulta(self):
        self.session.error = requests.Timeout()
        self.assertStatus(503)
        self.session.error = None
        self.assertEqual(self.resolve()["usuario_id"], "u1")
        self.assertEqual(len(self.session.calls), 2)

    def test_no_se_confunde_fallo_con_permitido_si_las_credenciales_no_existen(self):
        checker = rev.RevocationChecker(
            settings=rev.RevocationSettings(token_revocation_check="enforce"),
            session_factory=mock.Mock(side_effect=google_exceptions.DefaultCredentialsError("x")),
        )
        with mock.patch.object(auth_mod, "revocation_checker", checker):
            self.assertStatus(503)

    def test_rutas_publicas_no_dependen_del_proveedor(self):
        self.session.error = requests.Timeout()
        self.assertEqual(asyncio.run(health_routes.health_check())["status"], "ok")
        self.assertEqual(self.session.calls, [])


class CacheAndInstances(Base):
    def test_una_sola_consulta_por_token_dentro_del_cache(self):
        for _ in range(5):
            self.resolve()
        self.assertEqual(len(self.session.calls), 1)
        self.assertEqual(self.db_calls.count("find_user"), 1)

    def test_no_se_consulta_si_el_token_ya_es_invalido(self):
        with mock.patch.object(id_token_module, "verify_firebase_token", side_effect=ValueError("expired")):
            self.assertStatus(401)
        with mock.patch.object(id_token_module, "verify_firebase_token", side_effect=google_exceptions.GoogleAuthError("sig")):
            self.assertStatus(401)
        self.assertEqual(self.session.calls, [])
        self.assertEqual(self.db_calls, [])

    def test_claims_de_emisor_o_dominio_incorrecto_no_llegan_al_proveedor(self):
        for bad in ({"iss": "https://evil.example/x"}, {"email": "ana@otro.mx"}, {"email_verified": False},
                    {"firebase": {"sign_in_provider": "password"}}):
            with self.subTest(bad=bad):
                cache.user_cache.clear()
                self.claims = claims(**bad)
                with self.assertRaises(HTTPException):
                    self.resolve()
        self.assertEqual(self.session.calls, [])

    def test_usuario_local_inactivo_se_rechaza_aunque_el_proveedor_lo_acepte(self):
        self.user_row["activo"] = False
        self.assertStatus(403)

    def test_usuario_local_desactivado_con_cache_retraso_maximo_es_el_ttl(self):
        self.resolve()                                     # entra en cache
        self.user_row["activo"] = False                    # baja local
        self.assertEqual(self.resolve()["usuario_id"], "u1", "la misma instancia lo conserva hasta que venza el cache")
        self.assertEqual(cache.user_cache.default_ttl, 60)

        cache.user_cache.clear()                           # = vencimiento del TTL (o instancia nueva)
        self.assertStatus(403)

    def test_revocacion_dos_instancias_se_observa_como_maximo_tras_el_ttl(self):
        # Instancia A ya tiene el token en cache; B no. La revocacion ocurre despues.
        cache_a = cache.TTLCache(default_ttl=60)
        cache_b = cache.TTLCache(default_ttl=60)
        clock = [1000.0]

        with mock.patch("app.utils.cache.time.monotonic", lambda: clock[0]):
            with mock.patch.object(auth_mod, "user_cache", cache_a):
                self.resolve()
            self.session.record["validSince"] = str(int(time.time()) + 1)          # revocacion posterior
            clock[0] += 30

            with mock.patch.object(auth_mod, "user_cache", cache_b):
                self.assertStatus(401)                                               # B (sin cache) la ve de inmediato

            with mock.patch.object(auth_mod, "user_cache", cache_a):
                self.assertEqual(self.resolve()["usuario_id"], "u1")                 # A aun tiene el token (dentro del TTL)
                clock[0] += 31                                                       # pasan 61 s en total
                self.assertStatus(401)                                               # A ya la observa: gap maximo = TTL

    def test_el_cache_no_usa_el_token_en_claro_como_clave(self):
        self.resolve()
        keys = list(cache.user_cache._data)
        self.assertTrue(keys)
        for key in keys:
            self.assertNotIn("TOKENMARK", str(key))


class NoTokenLeaks(Base):
    def test_el_token_no_aparece_en_logs_ni_en_errores(self):
        cases = [
            lambda: setattr(self.session, "error", requests.Timeout(FAKE_TOKEN)),
            lambda: setattr(self.session, "record", {"disabled": True}),
        ]
        for prepare in cases:
            with self.subTest(case=cases.index(prepare)):
                cache.user_cache.clear()
                self.session.error = None
                prepare()
                with mock.patch.object(rev, "logger") as fake_logger:
                    with self.assertRaises(HTTPException) as ctx:
                        self.resolve()
                logged = repr(fake_logger.mock_calls)
                text = logged + str(ctx.exception.detail) + repr(ctx.exception.headers)
                self.assertNotIn("TOKENMARK", text)
                self.assertNotIn(FAKE_TOKEN, text)

    def test_el_modulo_no_usa_llaves_json_ni_credenciales_json(self):
        with open(rev.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for forbidden in ("from_service_account", "service_account_info", "credenciales-json", "private_key",
                          "base64", "os.environ"):
            self.assertNotIn(forbidden, source)
        self.assertNotIn("firebase_admin", source)

    def test_get_current_user_aplica_el_chequeo_con_el_encabezado_bearer(self):
        request = mock.Mock()
        request.client.host = "203.0.113.9"
        request.headers = {}
        self.session.record["disabled"] = True
        with self.assertRaises(HTTPException) as ctx:
            get_current_user(request, authorization="Bearer " + FAKE_TOKEN)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(self.db_calls, [])


class OffMatrix(Base):
    """Filas de la matriz A-31 con la revocacion APAGADA (estado actual de produccion): comportamiento documentado, sin consulta al proveedor."""

    def setUp(self):
        super().setUp()
        self.off = make_checker(self.session, "off")
        patcher = mock.patch.object(auth_mod, "revocation_checker", self.off)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_token_revocado_o_de_cuenta_deshabilitada_se_acepta_con_off_y_no_hay_consulta(self):
        self.session.record.update({"disabled": True, "validSince": str(int(time.time()) + 100)})
        self.assertEqual(self.resolve()["usuario_id"], "u1")
        self.assertEqual(self.session.calls, [], "con off no se consulta al proveedor: por eso A-31 sigue abierto")

    def test_expirado_malformado_y_de_firma_invalida_se_rechazan_aunque_este_off(self):
        for error in (ValueError("Token expired, 1 < 2"), ValueError("Could not verify token signature."), google_exceptions.GoogleAuthError("x")):
            with self.subTest(error=type(error).__name__ + str(error)):
                cache.user_cache.clear()
                with mock.patch.object(id_token_module, "verify_firebase_token", side_effect=error):
                    self.assertStatus(401)

        self.assertEqual(self.session.calls, [])

    def test_fallo_de_certificados_es_503_aunque_este_off(self):
        with mock.patch.object(id_token_module, "verify_firebase_token", side_effect=google_exceptions.TransportError("certs")):
            self.assertEqual(self.assertStatus(503).detail, MSG_AUTH_UNAVAILABLE)


class EnvironmentParsing(unittest.TestCase):
    """TOKEN_REVOCATION_CHECK se lee del entorno con el parser actual (Literal): solo `off`, `observe` y `enforce`; cualquier otro valor impide arrancar."""

    def build(self, value):
        env = {} if value is None else {"TOKEN_REVOCATION_CHECK": value}

        with mock.patch.dict(os.environ, env, clear=False):
            if value is None:
                os.environ.pop("TOKEN_REVOCATION_CHECK", None)

            return rev.RevocationSettings(_env_file=None)

    def test_sin_variable_es_off(self):
        self.assertFalse(self.build(None).enforced)

    def test_off_y_enforce(self):
        self.assertFalse(self.build("off").enforced)
        self.assertTrue(self.build("enforce").enforced)

    def test_on_true_1_0_y_vacio_no_arrancan_nunca_quedan_como_desactivado_en_silencio(self):
        for value in ("on", "true", "1", "0", "false", "ENFORCE", " enforce", ""):
            with self.subTest(value=value), self.assertRaises(Exception):
                self.build(value)


class ProductionWarning(unittest.TestCase):
    """El aviso de produccion con la revocacion apagada se conserva y desaparece solo cuando se activa (se ejecuta el modulo aparte, sin tocar el real)."""

    def load(self, *, production, value):
        import importlib.util

        fake_settings = mock.Mock(is_production=production)
        spec = importlib.util.spec_from_file_location("token_revocation_warning_probe", rev.__file__)
        module = importlib.util.module_from_spec(spec)

        with mock.patch.dict(os.environ, {"TOKEN_REVOCATION_CHECK": value}), mock.patch("app.config.settings", fake_settings):
            with self.assertLogs("token_revocation_warning_probe", level="DEBUG") as logs:
                logging.getLogger("token_revocation_warning_probe").debug("probe")      # garantiza que assertLogs no falle cuando no hay warning
                spec.loader.exec_module(module)

        return [r for r in logs.records if r.levelname == "WARNING"]

    def test_produccion_y_off_avisa_a31(self):
        warnings = self.load(production=True, value="off")
        self.assertEqual(len(warnings), 1)
        self.assertIn("A-31", warnings[0].getMessage())
        self.assertIn("TOKEN_REVOCATION_CHECK=off", warnings[0].getMessage())

    def test_produccion_y_enforce_no_avisa(self):
        self.assertEqual(self.load(production=True, value="enforce"), [])

    def test_fuera_de_produccion_y_off_no_avisa(self):
        self.assertEqual(self.load(production=False, value="off"), [])


class AuthMeEndpoint(Base):
    """GET /auth/me por ASGI (la ruta real, con get_current_user): contrato HTTP con TOKEN_REVOCATION_CHECK=enforce y con off."""

    def setUp(self):
        super().setUp()
        rl.rate_limiter.reset()
        self.addCleanup(rl.rate_limiter.reset)

    def me(self, token=FAKE_TOKEN, header="auto"):
        headers = [] if header is None else [("Authorization", f"Bearer {token}" if header == "auto" else header)]
        status, response_headers, body = asyncio.run(arequest("GET", "/auth/me", headers=headers))

        return status, response_headers, json.loads(body or b"{}")

    def assertUniform401(self, result):
        status, headers, body = result
        self.assertEqual(status, 401)
        self.assertEqual(body, {"detail": MSG_UNAUTHENTICATED})
        self.assertEqual(headers.get("www-authenticate"), "Bearer")

    def test_token_valido_es_200_y_consulta_una_vez(self):
        status, _, body = self.me()
        self.assertEqual(status, 200)
        self.assertEqual(body["email"], f"ana@{DOMAIN}")
        self.assertNotIn("catalog_grants", body)
        self.assertEqual(len(self.session.calls), 1)

    def test_sin_token_es_401_sin_consultar_al_proveedor(self):
        self.assertUniform401(self.me(header=None))
        self.assertUniform401(self.me(header="Basic abc"))
        self.assertEqual(self.session.calls, [])

    def test_token_revocado_con_enforce_es_401_uniforme(self):
        self.session.record["validSince"] = str(int(time.time()) - 5)
        self.assertUniform401(self.me())

    def test_cuenta_deshabilitada_y_cuenta_eliminada_dan_la_misma_respuesta_que_un_token_revocado(self):
        self.session.record["disabled"] = True
        disabled = self.me()
        cache.user_cache.clear()
        self.session.record["disabled"] = False
        self.session.users_override = []
        deleted = self.me()
        self.assertUniform401(disabled)
        self.assertUniform401(deleted)                      # misma respuesta publica (no se distingue el motivo); x-request-id sí difiere

    def test_expirado_firma_invalida_y_malformado_son_401(self):
        for error in (ValueError("Token expired"), ValueError("Could not verify token signature."), google_exceptions.GoogleAuthError("x")):
            with self.subTest(error=str(error)):
                cache.user_cache.clear()
                with mock.patch.object(id_token_module, "verify_firebase_token", side_effect=error):
                    self.assertUniform401(self.me())

        self.assertUniform401(self.me(token="no-es-un-jwt"))
        self.assertEqual(self.session.calls, [])

    def test_proveedor_caido_es_503_generico_nunca_500_ni_acceso(self):
        for error in (requests.Timeout("secret-host.internal"), google_exceptions.RefreshError("invalid_grant secret")):
            with self.subTest(error=type(error).__name__):
                cache.user_cache.clear()
                self.session.error = error
                status, _, body = self.me()
                self.assertEqual((status, body), (503, {"detail": MSG_AUTH_UNAVAILABLE}))

    def test_fallo_de_certificados_de_google_es_503(self):
        with mock.patch.object(id_token_module, "verify_firebase_token", side_effect=google_exceptions.TransportError("certs")):
            self.assertEqual(self.me()[:3:2], (503, {"detail": MSG_AUTH_UNAVAILABLE}))

    def test_ninguna_respuesta_filtra_detalles_de_firebase(self):
        leaks = ("uid-1", "validsince", "tokensvalidafter", "disabled", "revoked", "identitytoolkit", "traceback", "secret", "firebase")
        scenarios = [lambda: self.session.record.update(validSince=str(int(time.time()) - 5)),
                     lambda: self.session.record.update(disabled=True),
                     lambda: setattr(self.session, "error", requests.Timeout("secret"))]

        for prepare in scenarios:
            cache.user_cache.clear()
            self.session.record = {"localId": "uid-1"}
            self.session.error = None
            prepare()
            status, headers, body = self.me()
            self.assertIn(status, (401, 503))
            text = (json.dumps(body) + json.dumps(headers)).lower()
            for word in leaks:
                self.assertNotIn(word, text, word)

    def test_con_off_un_token_revocado_pasa_y_no_hay_consulta(self):
        with mock.patch.object(auth_mod, "revocation_checker", make_checker(self.session, "off")):
            self.session.record.update({"disabled": True, "validSince": str(int(time.time()) + 100)})
            self.assertEqual(self.me()[0], 200)

        self.assertEqual(self.session.calls, [])


if __name__ == "__main__":
    unittest.main()
