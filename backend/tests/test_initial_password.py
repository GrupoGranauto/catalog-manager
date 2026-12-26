"""Contrasena inicial temporal: la sesion no entra hasta que la persona la cambie. Identidades sinteticas, sin red."""

import unittest
from unittest import mock

from fastapi import HTTPException

from app.services import identity_gateway as gateway_module
from app.services.auth_service import PASSWORD_CHANGE_REQUIRED, auth_service
from app.services.identity_gateway import INITIAL_UID_PREFIX, IdentityGateway
from app.utils.cache import user_cache

UID = INITIAL_UID_PREFIX + "sintetico"
CREATED = 1_700_000_000_000


class Response:
    def __init__(self, status=200, body=None):
        self.status_code, self.body = status, body or {}

    def json(self):
        return self.body


class Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))

        return self.responses.pop(0)


def account(**values):
    return Response(body={"users": [{"localId": UID, "createdAt": str(CREATED), "passwordUpdatedAt": float(CREATED), **values}]})


def gateway(*responses):
    session = Session(*responses)

    return IdentityGateway(session=session, token_provider=lambda: "token"), session


class PasswordIsInitialTests(unittest.TestCase):
    def test_sin_cambio_sigue_siendo_inicial_y_se_vuelve_a_consultar(self):
        identities, session = gateway(account(), account(passwordUpdatedAt=CREATED + 900.0))

        self.assertTrue(identities.password_is_initial(UID))
        self.assertTrue(identities.password_is_initial(UID))
        self.assertEqual(len(session.calls), 2)

    def test_despues_del_cambio_deja_de_consultarse(self):
        identities, session = gateway(account(passwordUpdatedAt=CREATED + 60_000.0))

        self.assertFalse(identities.password_is_initial(UID))
        self.assertFalse(identities.password_is_initial(UID))
        self.assertEqual(len(session.calls), 1)

    def test_una_cuenta_normal_no_se_consulta(self):
        identities, session = gateway()

        self.assertFalse(identities.password_is_initial("cuenta-propia"))
        self.assertEqual(session.calls, [])

    def test_sin_datos_no_pasa_y_si_el_proveedor_falla_503(self):
        identities, _ = gateway(Response(body={}), Response(status=500))

        self.assertTrue(identities.password_is_initial(UID))

        with self.assertRaises(HTTPException) as ctx:
            identities.password_is_initial(UID)

        self.assertEqual(ctx.exception.status_code, 503)

    def test_el_alta_marca_la_cuenta(self):
        identities, session = gateway(Response())

        with mock.patch.object(IdentityGateway, "require_password_enabled"):
            identities.create_account("persona@ejemplo.com", "Temporal123")

        self.assertTrue(session.calls[0][1]["json"]["localId"].startswith(INITIAL_UID_PREFIX))


class SessionGateTests(unittest.TestCase):
    def claims(self, provider):
        return {"sub": UID, "firebase": {"sign_in_provider": provider}}

    def test_la_sesion_por_contrasena_inicial_no_entra(self):
        with mock.patch.object(gateway_module.identity_gateway, "password_is_initial", return_value=True):
            with self.assertRaises(HTTPException) as ctx:
                auth_service.require_own_password(self.claims("password"))

        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ctx.exception.detail["code"], PASSWORD_CHANGE_REQUIRED)

    def test_google_no_se_ve_afectado(self):
        with mock.patch.object(gateway_module.identity_gateway, "password_is_initial", return_value=True) as check:
            auth_service.require_own_password(self.claims("google.com"))

        check.assert_not_called()

    def test_el_control_corta_antes_de_leer_datos_y_no_se_cachea(self):
        user_cache.clear()

        with mock.patch.object(auth_service, "verify_token", return_value=self.claims("password")), \
                mock.patch.object(auth_service, "validate_identity", return_value="persona@ejemplo.com"), \
                mock.patch.object(auth_service, "check_revocation"), \
                mock.patch.object(auth_service, "get_registered_user") as lookup, \
                mock.patch.object(gateway_module.identity_gateway, "password_is_initial", return_value=True):
            with self.assertRaises(HTTPException):
                auth_service.resolve_current_user("token-sintetico")

        lookup.assert_not_called()
        self.assertFalse(auth_service.is_token_cached("token-sintetico"))


if __name__ == "__main__":
    unittest.main()
