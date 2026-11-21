"""A-31 (hardening): modo `observe` de TOKEN_REVOCATION_CHECK.

`observe` hace LA MISMA consulta al proveedor que `enforce` pero jamas bloquea: registra una linea JSON segura (mode, result, latency_ms) y
la autenticacion sigue. Los controles locales (firma, exp, aud, iss, dominio, usuario registrado y activo) no cambian. `off` no consulta y
`enforce` conserva su contrato (su cobertura vive en test_token_revocation.py y no se toca).

Se reutilizan los dobles de test_token_revocation (proveedor falso, sin red ni cuentas reales).

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import logging
import os
import time
import unittest
from unittest import mock

import requests
from google.auth import exceptions as google_exceptions

import test_token_revocation as base_tests
from test_token_revocation import DOMAIN, FAKE_TOKEN, PROJECT, claims, make_checker

from app.services import auth_service as auth_mod
from app.services import token_revocation as rev
from app.services.gcp_credentials import CredentialsError
from app.utils import cache
from app.utils import rate_limit as rl
from fastapi import HTTPException
from test_authorization import arequest

LOGGER = "app.services.token_revocation"


class ObserveBase(base_tests.Base):
    """La base original parchea un checker en `enforce`; aqui se sustituye por uno en el modo bajo prueba."""

    mode = "observe"

    def setUp(self):
        super().setUp()
        self.use_mode(self.mode)

    def use_mode(self, mode, session=None):
        self.checker = make_checker(session or self.session, mode)
        patcher = mock.patch.object(auth_mod, "revocation_checker", self.checker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def resolve_logged(self, token=FAKE_TOKEN):
        """Resuelve la identidad y devuelve (identidad, lineas JSON de telemetria)."""

        with self.assertLogs(LOGGER, level="DEBUG") as captured:
            logging.getLogger(LOGGER).debug("probe")                       # assertLogs falla si no hay ninguna linea
            identity = self.resolve(token)

        lines = [json.loads(r.getMessage()) for r in captured.records if r.getMessage().startswith("{")]

        return identity, lines


class Configuration(unittest.TestCase):
    """TOKEN_REVOCATION_CHECK acepta exactamente off | observe | enforce; cualquier otro valor impide arrancar."""

    def build(self, value):
        env = {} if value is None else {"TOKEN_REVOCATION_CHECK": value}

        with mock.patch.dict(os.environ, env, clear=False):
            if value is None:
                os.environ.pop("TOKEN_REVOCATION_CHECK", None)

            return rev.RevocationSettings(_env_file=None)

    def test_los_tres_valores_son_validos(self):
        flags = {"off": (False, False), "observe": (False, True), "enforce": (True, False)}

        for value, (enforced, observing) in flags.items():
            with self.subTest(value=value):
                settings = self.build(value)
                self.assertEqual((settings.enforced, settings.observing), (enforced, observing))

    def test_sin_variable_sigue_siendo_off(self):
        settings = self.build(None)
        self.assertEqual(settings.token_revocation_check, "off")
        self.assertFalse(settings.enforced or settings.observing)

    def test_cualquier_otro_valor_impide_arrancar(self):
        for value in ("on", "true", "1", "0", "false", "OBSERVE", "Observe", " observe", "observe ", "observer", "ENFORCE", " enforce", "", "shadow", "log"):
            with self.subTest(value=value), self.assertRaises(Exception):
                self.build(value)

    def test_enabled_significa_que_hay_consulta_al_proveedor(self):
        for mode, expected in (("off", False), ("observe", True), ("enforce", True)):
            self.assertEqual(make_checker(base_tests.FakeSession(), mode).enabled, expected, mode)


class OffIsUnchanged(ObserveBase):
    mode = "off"

    def test_off_no_llama_al_proveedor_ni_registra_telemetria(self):
        self.session.error = requests.Timeout("no debe llamarse")
        self.session.record["validSince"] = str(int(time.time()) - 5)          # revocado: con off se acepta igual

        with self.assertLogs(LOGGER, level="DEBUG") as captured:
            logging.getLogger(LOGGER).debug("probe")
            identity = self.resolve()

        self.assertEqual(identity["email"], f"ana@{DOMAIN}")
        self.assertEqual(self.session.calls, [])
        self.assertEqual([r for r in captured.records if "token_revocation_observe" in r.getMessage()], [])

    def test_off_nunca_construye_la_sesion_remota(self):
        factory = mock.Mock()
        checker = rev.RevocationChecker(settings=rev.RevocationSettings(token_revocation_check="off"), session_factory=factory)
        checker.check(claims())
        factory.assert_not_called()


class ObserveNeverBlocks(ObserveBase):
    """Regla central: ningun resultado ni error de la comprobacion remota convierte una autenticacion valida en 401/403/503."""

    def assertContinues(self, expected_result, http_status=None):
        identity, lines = self.resolve_logged()
        self.assertEqual(identity["usuario_id"], "u1")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["result"], expected_result)
        self.assertEqual(lines[0].get("http_status"), http_status)
        return lines[0]

    def test_remoto_ok(self):
        self.session.record["validSince"] = str(int(time.time()) - 3600)
        line = self.assertContinues("ok")
        self.assertEqual(len(self.session.calls), 1)
        self.assertEqual(line["mode"], "observe")

    def test_token_revocado_continua_y_se_registra_que_enforce_lo_habria_rechazado(self):
        self.session.record["validSince"] = str(int(time.time()) - 5)
        self.assertContinues("would_reject_revoked")

    def test_cuenta_deshabilitada_continua(self):
        self.session.record["disabled"] = True
        self.assertContinues("would_reject_disabled")

    def test_usuario_inexistente_en_el_proveedor_continua(self):
        self.session.users_override = []
        self.assertContinues("would_reject_not_found")

    def test_timeout_continua(self):
        self.session.error = requests.Timeout("secret-host.internal")
        self.assertContinues("timeout")

    def test_error_de_permisos_continua(self):
        self.session.status = 403
        self.session.raw = {"error": {"message": "PERMISSION_DENIED secret"}}
        self.assertContinues("permission_error", 403)

    def test_credenciales_rechazadas_401_es_error_de_permisos(self):
        self.session.status = 401
        self.session.raw = {}
        self.assertContinues("permission_error", 401)

    def test_error_generico_de_red_continua(self):
        self.session.error = requests.ConnectionError("secret-host.internal")
        self.assertContinues("network_error")

    def test_error_5xx_del_proveedor_continua(self):
        self.session.status = 503
        self.session.raw = {}
        self.assertContinues("remote_error", 503)

    def test_respuesta_ilegible_continua(self):
        self.session.raw = ValueError("no es json")
        self.assertContinues("invalid_response")

    def test_valid_since_ilegible_continua(self):
        self.session.record["validSince"] = "no-es-un-numero"
        self.assertContinues("invalid_response")

    def test_credenciales_ausentes_o_sin_refrescar_continua(self):
        for error in (google_exceptions.DefaultCredentialsError("x"), google_exceptions.RefreshError("invalid_grant secret")):
            with self.subTest(error=type(error).__name__):
                cache.user_cache.clear()
                self.session.error = error
                self.assertContinues("credentials_error")

    def test_llave_de_cuenta_no_valida_continua(self):
        def broken_factory():
            raise CredentialsError("La llave privada de GOOGLE_SERVICE_ACCOUNT_JSON no es valida.")

        self.checker = rev.RevocationChecker(settings=rev.RevocationSettings(token_revocation_check="observe"), session_factory=broken_factory)
        with mock.patch.object(auth_mod, "revocation_checker", self.checker):
            self.assertContinues("credentials_error")

    def test_un_error_inesperado_tampoco_bloquea(self):
        with mock.patch.object(self.checker, "_lookup", side_effect=RuntimeError("secret internal detail")):
            self.assertContinues("unexpected_error")

    def test_claims_sin_sub_o_iat_continuan_porque_observe_no_bloquea(self):
        # La validacion offline ya exige sub; aqui se comprueba que observe, por si solo, nunca rechaza.
        for broken in ({"sub": ""}, {"iat": None}, {"iat": True}):
            with self.subTest(broken=broken):
                self.checker.check(claims(**broken))                       # no lanza

    def test_propiedad_observe_equivale_a_off_si_la_autenticacion_local_es_valida(self):
        scenarios = [
            ("remoto ok", lambda: None),
            ("revocado", lambda: self.session.record.update(validSince=str(int(time.time()) - 5))),
            ("deshabilitado", lambda: self.session.record.update(disabled=True)),
            ("no encontrado", lambda: setattr(self.session, "users_override", [])),
            ("timeout", lambda: setattr(self.session, "error", requests.Timeout("x"))),
            ("403", lambda: (setattr(self.session, "status", 403), setattr(self.session, "raw", {}))),
            ("5xx", lambda: (setattr(self.session, "status", 500), setattr(self.session, "raw", {}))),
            ("ilegible", lambda: setattr(self.session, "raw", ValueError("x"))),
        ]

        for name, prepare in scenarios:
            with self.subTest(name):
                cache.user_cache.clear()
                self.session.record = {"localId": "uid-1"}
                self.session.error = None
                self.session.status = 200
                self.session.raw = None
                self.session.users_override = None
                prepare()

                with mock.patch.object(auth_mod, "revocation_checker", make_checker(self.session, "off")):
                    expected = self.resolve()

                cache.user_cache.clear()
                self.assertEqual(self.resolve(), expected)                  # misma identidad: observe no cambia el resultado


class LocalBarriersStillApply(ObserveBase):
    """observe solo vuelve no bloqueante la revocacion remota: los controles locales rechazan como antes."""

    def test_usuario_local_inactivo_sigue_siendo_403(self):
        self.user_row["activo"] = False
        self.assertEqual(self.assertStatus(403).status_code, 403)

    def test_usuario_no_registrado_sigue_siendo_403(self):
        self.user_row = None
        self.assertStatus(403)

    def test_dominio_no_permitido_sigue_siendo_403_sin_consultar_al_proveedor(self):
        self.claims = claims(email="ana@otro-dominio.example")
        self.assertStatus(403)
        self.assertEqual(self.session.calls, [])

    def test_correo_no_verificado_sigue_siendo_401_sin_consultar_al_proveedor(self):
        self.claims = claims(email_verified=False)
        self.assertStatus(401)
        self.assertEqual(self.session.calls, [])

    def test_emisor_o_proveedor_incorrectos_siguen_siendo_401_sin_consultar_al_proveedor(self):
        for overrides in ({"iss": "https://securetoken.google.com/otro-proyecto"}, {"firebase": {"sign_in_provider": "password"}}):
            with self.subTest(overrides=overrides):
                cache.user_cache.clear()
                self.claims = claims(**overrides)
                self.assertStatus(401)

        self.assertEqual(self.session.calls, [])

    def test_token_expirado_o_de_firma_invalida_siguen_siendo_401(self):
        for error in (ValueError("Token expired"), ValueError("Could not verify token signature.")):
            with self.subTest(error=str(error)), mock.patch.object(base_tests.id_token_module, "verify_firebase_token", side_effect=error):
                cache.user_cache.clear()
                self.assertStatus(401)

        self.assertEqual(self.session.calls, [])

    def test_fallo_de_certificados_de_google_sigue_siendo_503(self):
        with mock.patch.object(base_tests.id_token_module, "verify_firebase_token", side_effect=google_exceptions.TransportError("certs")):
            self.assertStatus(503)


class SameRouteAsEnforce(ObserveBase):
    """observe y enforce usan la misma consulta; solo cambia lo que se hace con el resultado."""

    def test_misma_url_cuerpo_y_timeout(self):
        enforce_session = base_tests.FakeSession()
        self.use_mode("enforce", enforce_session)
        self.resolve()
        cache.user_cache.clear()
        self.use_mode("observe")
        self.resolve()

        self.assertEqual(self.session.calls, enforce_session.calls)
        self.assertEqual(self.session.calls[0]["timeout"], 3.0)

    def test_donde_observe_continua_enforce_rechaza(self):
        cases = [
            (lambda s: s.record.update(validSince=str(int(time.time()) - 5)), 401),
            (lambda s: s.record.update(disabled=True), 401),
            (lambda s: setattr(s, "users_override", []), 401),
            (lambda s: setattr(s, "error", requests.Timeout("x")), 503),
            (lambda s: (setattr(s, "status", 403), setattr(s, "raw", {})), 503),
        ]

        for prepare, enforce_status in cases:
            with self.subTest(enforce_status=enforce_status):
                cache.user_cache.clear()
                self.session.record = {"localId": "uid-1"}
                self.session.error = None
                self.session.status = 200
                self.session.raw = None
                self.session.users_override = None
                prepare(self.session)

                self.use_mode("observe")
                self.assertEqual(self.resolve()["usuario_id"], "u1")          # observe: continua

                cache.user_cache.clear()
                self.use_mode("enforce")

                with self.assertRaises(HTTPException) as ctx:
                    self.resolve()

                self.assertEqual(ctx.exception.status_code, enforce_status)   # enforce conserva su contrato

    def test_enforce_no_registra_telemetria_de_observe(self):
        self.use_mode("enforce")

        with self.assertLogs(LOGGER, level="DEBUG") as captured:
            logging.getLogger(LOGGER).debug("probe")
            self.resolve()

        self.assertEqual([r for r in captured.records if "token_revocation_observe" in r.getMessage()], [])

    def test_control_negativo_una_implementacion_que_reutiliza_la_rama_bloqueante_se_detecta(self):
        """Si observe reutilizara por error la rama de enforce, un fallo remoto bloquearia: las pruebas de arriba lo detectarian."""

        def buggy_check(checker, claims_):
            if checker.enabled:
                checker._evaluate(claims_)                                  # bug: sin distinguir observe de enforce

        self.session.error = requests.Timeout("x")

        with mock.patch.object(rev.RevocationChecker, "check", buggy_check):
            with self.assertRaises(HTTPException) as ctx:
                self.resolve()

        self.assertEqual(ctx.exception.status_code, 503)

        cache.user_cache.clear()
        identity, lines = self.resolve_logged()                              # implementacion real: continua
        self.assertEqual(identity["usuario_id"], "u1")
        self.assertEqual(lines[0]["result"], "timeout")


class Telemetry(ObserveBase):
    def test_linea_estructurada_con_mode_result_y_latency_ms_determinista(self):
        fake_time = mock.Mock(monotonic=mock.Mock(side_effect=[100.0, 100.25]))

        with mock.patch.object(rev, "time", fake_time):
            _, lines = self.resolve_logged()

        self.assertEqual(lines, [{"event": "token_revocation_observe", "mode": "observe", "result": "ok", "latency_ms": 250.0}])

    def test_la_latencia_se_mide_tambien_cuando_hay_error(self):
        self.session.error = requests.Timeout("x")
        fake_time = mock.Mock(monotonic=mock.Mock(side_effect=[5.0, 8.0]))

        with mock.patch.object(rev, "time", fake_time):
            _, lines = self.resolve_logged()

        self.assertEqual((lines[0]["result"], lines[0]["latency_ms"]), ("timeout", 3000.0))

    def test_nivel_info_si_ok_y_warning_si_habria_rechazado_o_fallo(self):
        for prepare, level in ((lambda: None, "INFO"), (lambda: self.session.record.update(disabled=True), "WARNING"), (lambda: setattr(self.session, "error", requests.Timeout("x")), "WARNING")):
            with self.subTest(level=level):
                cache.user_cache.clear()
                self.session.record = {"localId": "uid-1"}
                self.session.error = None
                prepare()

                with self.assertLogs(LOGGER, level="DEBUG") as captured:
                    logging.getLogger(LOGGER).debug("probe")
                    self.resolve()

                levels = [r.levelname for r in captured.records if "token_revocation_observe" in r.getMessage()]
                self.assertEqual(levels, [level])

    def test_categorias_estables(self):
        seen = set()
        scenarios = [
            lambda: None,
            lambda: self.session.record.update(validSince=str(int(time.time()) - 5)),
            lambda: self.session.record.update(disabled=True),
            lambda: setattr(self.session, "users_override", []),
            lambda: setattr(self.session, "error", requests.Timeout("x")),
            lambda: setattr(self.session, "error", requests.ConnectionError("x")),
            lambda: setattr(self.session, "error", google_exceptions.RefreshError("x")),
            lambda: (setattr(self.session, "status", 403), setattr(self.session, "raw", {})),
            lambda: (setattr(self.session, "status", 500), setattr(self.session, "raw", {})),
            lambda: setattr(self.session, "raw", ValueError("x")),
        ]

        for prepare in scenarios:
            cache.user_cache.clear()
            self.session.record = {"localId": "uid-1"}
            self.session.error = None
            self.session.status = 200
            self.session.raw = None
            self.session.users_override = None
            prepare()
            seen.add(self.resolve_logged()[1][0]["result"])

        self.assertEqual(seen, {"ok", "would_reject_revoked", "would_reject_disabled", "would_reject_not_found", "timeout", "network_error",
                                "credentials_error", "permission_error", "remote_error", "invalid_response"})

    def test_ni_el_token_ni_el_correo_ni_el_uid_aparecen_en_los_logs(self):
        self.session.error = requests.Timeout(f"{FAKE_TOKEN} ana@{DOMAIN} uid-1")

        with self.assertLogs(LOGGER, level="DEBUG") as captured:
            logging.getLogger(LOGGER).debug("probe")
            self.resolve()

        text = "\n".join(r.getMessage() for r in captured.records) + repr([r.args for r in captured.records])

        for forbidden in ("TOKENMARK", FAKE_TOKEN, f"ana@{DOMAIN}", "uid-1", "Bearer", "Authorization", "private_key", "secret"):
            self.assertNotIn(forbidden, text, forbidden)

    def test_la_telemetria_solo_tiene_campos_conocidos(self):
        self.session.status = 403
        self.session.raw = {}
        _, lines = self.resolve_logged()
        self.assertLessEqual(set(lines[0]), {"event", "mode", "result", "latency_ms", "http_status"})


class CacheBehaviour(ObserveBase):
    """La consulta ocurre en el camino de cache miss de resolve_current_user: clave = SHA-256 del token, TTL <= 60 s, por instancia."""

    def test_una_sola_consulta_por_token_dentro_del_cache_aunque_falle(self):
        self.session.error = requests.Timeout("x")

        for _ in range(5):
            self.resolve()

        self.assertEqual(self.session.calls and len(self.session.calls), 1)

    def test_tokens_distintos_consultan_por_separado(self):
        self.resolve(FAKE_TOKEN)
        self.resolve(FAKE_TOKEN + "OTRO")
        self.assertEqual(len(self.session.calls), 2)

    def test_al_vencer_el_cache_se_vuelve_a_consultar(self):
        self.resolve()
        cache.user_cache.clear()                                            # equivale a expirar el TTL de 60 s
        self.resolve()
        self.assertEqual(len(self.session.calls), 2)

    def test_el_cache_no_usa_el_token_en_claro_como_clave(self):
        self.resolve()
        self.assertNotIn(FAKE_TOKEN, repr(getattr(cache.user_cache, "_data", getattr(cache.user_cache, "__dict__", {}))))


class AuthMeObserve(ObserveBase):
    """Contrato HTTP de GET /auth/me con observe: jamas 401/503 por la comprobacion remota."""

    def setUp(self):
        super().setUp()
        rl.rate_limiter.reset()
        self.addCleanup(rl.rate_limiter.reset)

    def me(self):
        status, _, body = asyncio.run(arequest("GET", "/auth/me", headers=[("Authorization", f"Bearer {FAKE_TOKEN}")]))

        return status, json.loads(body or b"{}")

    def test_revocado_proveedor_caido_y_permiso_denegado_dan_200(self):
        scenarios = [
            lambda: self.session.record.update(validSince=str(int(time.time()) - 5)),
            lambda: self.session.record.update(disabled=True),
            lambda: setattr(self.session, "error", requests.Timeout("secret")),
            lambda: (setattr(self.session, "status", 403), setattr(self.session, "raw", {})),
        ]

        for prepare in scenarios:
            cache.user_cache.clear()
            self.session.record = {"localId": "uid-1"}
            self.session.error = None
            self.session.status = 200
            self.session.raw = None
            prepare()
            status, body = self.me()
            self.assertEqual(status, 200)
            self.assertEqual(body["email"], f"ana@{DOMAIN}")

    def test_usuario_local_inactivo_sigue_siendo_403(self):
        self.user_row["activo"] = False
        self.assertEqual(self.me()[0], 403)


class ProductionWarning(unittest.TestCase):
    def load(self, *, production, value):
        import importlib.util

        fake_settings = mock.Mock(is_production=production)
        spec = importlib.util.spec_from_file_location("token_revocation_observe_probe", rev.__file__)
        module = importlib.util.module_from_spec(spec)

        with mock.patch.dict(os.environ, {"TOKEN_REVOCATION_CHECK": value}), mock.patch("app.config.settings", fake_settings):
            with self.assertLogs("token_revocation_observe_probe", level="DEBUG") as logs:
                logging.getLogger("token_revocation_observe_probe").debug("probe")
                spec.loader.exec_module(module)

        return [r.getMessage() for r in logs.records if r.levelname == "WARNING"]

    def test_produccion_y_observe_avisa_que_no_bloquea(self):
        warnings = self.load(production=True, value="observe")
        self.assertEqual(len(warnings), 1)
        self.assertIn("TOKEN_REVOCATION_CHECK=observe", warnings[0])
        self.assertIn("NO se bloquea", warnings[0])

    def test_produccion_y_off_conserva_el_aviso_original(self):
        warnings = self.load(production=True, value="off")
        self.assertEqual(len(warnings), 1)
        self.assertIn("TOKEN_REVOCATION_CHECK=off en produccion", warnings[0])

    def test_produccion_y_enforce_no_avisa(self):
        self.assertEqual(self.load(production=True, value="enforce"), [])

    def test_fuera_de_produccion_observe_no_avisa(self):
        self.assertEqual(self.load(production=False, value="observe"), [])


class NoNewMachinery(unittest.TestCase):
    def test_observe_no_usa_hilos_ni_tareas_en_segundo_plano_ni_dependencias_nuevas(self):
        with open(rev.__file__, encoding="utf8") as handle:
            source = handle.read()

        for forbidden in ("Thread(", "threading.Timer", "asyncio", "concurrent.futures", "ThreadPoolExecutor", "create_task"):
            self.assertNotIn(forbidden, source, forbidden)

        self.assertEqual(PROJECT, "base-maestra-gn")


if __name__ == "__main__":
    unittest.main()
