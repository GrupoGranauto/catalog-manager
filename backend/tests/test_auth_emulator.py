"""Emulador de Firebase Auth: solo development; production rechaza su configuracion y sus tokens. Sin red."""

import time
import unittest
from unittest import mock

from fastapi import HTTPException
from google.auth import crypt, jwt

from app import environments as env
from app.services import auth_service as auth_module
from app.services.identity_gateway import IdentityGateway
from app.services.token_revocation import RevocationChecker
from app.utils import auth as auth_header
from tests_support_settings import DEV, PROD, build

DEMO = "demo-catalog-manager-qa"
EMULATOR = {**DEV, "firebase_project_id": DEMO, "firebase_auth_emulator_host": "127.0.0.1:9099"}


class _Unsigned(crypt.Signer):
    key_id = None

    def sign(self, message):
        return b""


def emulator_token(project=DEMO, **changes):
    now = int(time.time())
    claims = {"aud": project, "iss": f"https://securetoken.google.com/{project}", "sub": "u1", "iat": now, "exp": now + 600, **changes}

    return jwt.encode(_Unsigned(), claims, header={"alg": "none", "typ": "JWT"}).decode()


class ConfigurationTests(unittest.TestCase):
    def rejected(self, values):
        with self.assertRaises(Exception) as ctx:
            build(**values)

        self.assertIn("emulador", str(ctx.exception))

    def test_development_con_las_tres_condiciones(self):
        settings = build(**EMULATOR)

        self.assertTrue(env.auth_emulator_active(settings))
        self.assertEqual(env.identity_toolkit_url(settings), "http://127.0.0.1:9099/identitytoolkit.googleapis.com/v1")

    def test_cualquier_otra_combinacion_impide_arrancar(self):
        for values in (
            {**PROD, "firebase_auth_emulator_host": "127.0.0.1:9099"},
            {**PROD, "firebase_project_id": DEMO},
            {**PROD, "firebase_project_id": DEMO, "firebase_auth_emulator_host": "127.0.0.1:9099"},
            {**DEV, "firebase_auth_emulator_host": "127.0.0.1:9099"},                        # proyecto real contra el emulador
            {**DEV, "firebase_project_id": DEMO},                                            # proyecto demo sin emulador
            {**EMULATOR, "firebase_auth_emulator_host": "emulador.ejemplo.com:9099"},
            {**EMULATOR, "firebase_project_id": "demo-otro"},
        ):
            with self.subTest(values=values):
                self.rejected(values)

    def test_sin_emulador_se_usa_el_servicio_de_google(self):
        for values in (DEV, PROD):
            self.assertEqual(env.identity_toolkit_url(build(**values)), "https://identitytoolkit.googleapis.com/v1")


class TokenTests(unittest.TestCase):
    def verify(self, settings, token):
        with mock.patch.object(auth_module, "settings", settings):
            return auth_module.AuthService().verify_token(token)

    def test_el_emulador_se_acepta_solo_con_el_modo_activo(self):
        self.assertEqual(self.verify(build(**EMULATOR), emulator_token())["sub"], "u1")

    def test_production_y_development_sin_emulador_rechazan_sus_tokens(self):
        # La verificacion real de google-auth: se sustituye solo la descarga de certificados.
        with mock.patch("google.oauth2.id_token._fetch_certs", return_value={}):
            for values in (PROD, DEV):
                for project in (DEMO, "base-maestra-gn"):
                    with self.subTest(values=values["environment"], project=project), self.assertRaises(HTTPException) as ctx:
                        self.verify(build(**values), emulator_token(project))

                    self.assertEqual(ctx.exception.status_code, 401)

    def test_con_emulador_se_siguen_exigiendo_audiencia_vigencia_emisor_y_forma(self):
        signed = emulator_token() + "firma"
        for token in (
            emulator_token("base-maestra-gn"), emulator_token(exp=int(time.time()) - 5), emulator_token(iat=int(time.time()) + 3600),
            emulator_token(iss="https://securetoken.google.com/otro"), emulator_token(sub=""), signed, "no-es-un-token",
        ):
            with self.subTest(token=token[:20]), self.assertRaises(HTTPException):
                self.verify(build(**EMULATOR), token)


class BearerFormatTests(unittest.TestCase):
    def test_un_token_sin_firma_solo_pasa_el_formato_con_el_emulador(self):
        header = f"Bearer {emulator_token()}"

        with mock.patch.object(auth_header, "settings", build(**EMULATOR)):
            self.assertEqual(auth_header.extract_bearer_token(header), emulator_token())

        for values in (PROD, DEV):
            with self.subTest(environment=values["environment"]), mock.patch.object(auth_header, "settings", build(**values)), self.assertRaises(HTTPException):
                auth_header.extract_bearer_token(header)


class NoRealCredentialsTests(unittest.TestCase):
    def test_con_emulador_no_se_cargan_credenciales_reales(self):
        settings = build(**EMULATOR)

        with mock.patch("app.services.identity_gateway.settings", settings), mock.patch("google.auth.default") as default:
            self.assertEqual(IdentityGateway()._service_token(), "owner")

        with mock.patch("app.services.token_revocation.app_settings", settings), mock.patch("google.auth.default") as default_rev:
            session = RevocationChecker._default_session()

        self.assertEqual(session.headers["Authorization"], "Bearer owner")
        default.assert_not_called()
        default_rev.assert_not_called()
