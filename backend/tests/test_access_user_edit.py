"""Edicion de correo, contrasena y telefono desde Accesos. Sin red: repositorios en memoria e identidades simuladas."""

from unittest import mock

from fastapi import HTTPException

from app.config import settings
from app.services.identity_gateway import IdentityGateway
from test_user_lifecycle import ADMIN_A, Base, SUPER, code

NEW = "ana.nueva@grupogranauto.mx"
VALID = "Temporal123"


class EditUser(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(type(settings), "sign_in_providers", new_callable=mock.PropertyMock, return_value=["google.com", "password"])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.profiles.repo.update_user_email = lambda usuario_id, email: self.users.users[usuario_id].update(email=email)
        self.profiles.repo.update_user_name = lambda usuario_id, nombre: self.users.users[usuario_id].update(nombre=nombre)

    def email_of(self, usuario_id="u-ana"):
        return self.users.users[usuario_id]["email"]

    def test_superadmin_cambia_correo_contrasena_y_telefono(self):
        result = self.access.update_user(SUPER, "u-ana", email=NEW.upper(), password=VALID, telefono="6621234567")

        self.assertEqual(sorted(result["changed"]), ["email", "password", "telefono"])
        self.assertEqual(self.email_of(), NEW)
        self.identities.set_password.assert_called_once_with(NEW, VALID)
        self.assertEqual(self.profiles.repo.get("u-ana", ("telefono",))["telefono"], "6621234567")
        self.assertNotIn(VALID, str(self.events.call_args_list))

    def test_admin_de_organizacion_no_cambia_correo_ni_contrasena(self):
        before = self.email_of()

        self.assertEqual(code(self, 403, self.access.update_user, ADMIN_A, "u-ana", email=NEW), "EMAIL_NOT_EDITABLE")
        self.assertEqual(code(self, 403, self.access.update_user, ADMIN_A, "u-ana", password=VALID), "PASSWORD_NOT_EDITABLE")
        self.assertEqual(self.email_of(), before)
        self.identities.set_password.assert_not_called()

    def test_nunca_sobre_un_superadministrador(self):
        self.settings(super_admin_emails=f"{SUPER['email']},{self.email_of()}")

        self.assertEqual(code(self, 403, self.access.update_user, SUPER, "u-ana", email=NEW), "EMAIL_NOT_EDITABLE")
        self.assertEqual(code(self, 403, self.access.update_user, SUPER, "u-ana", password=VALID), "PASSWORD_NOT_EDITABLE")

    def test_correo_de_otra_persona_o_reservado_no_escribe_nada(self):
        other = next(user for key, user in self.users.users.items() if key != "u-ana")

        for email in (other["email"], SUPER["email"]):
            self.settings(super_admin_emails=SUPER["email"])
            self.assertEqual(code(self, 409, self.access.update_user, SUPER, "u-ana", email=email, telefono="6621234567"), "EMAIL_TAKEN")

        self.assertNotIn("telefono", self.profiles.repo.get("u-ana", ("telefono",)) or {})

    def test_contrasena_invalida_no_escribe_nada(self):
        before = self.email_of()

        with self.assertRaises(HTTPException) as caught:
            self.access.update_user(SUPER, "u-ana", email=NEW, password="corta")

        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.email_of(), before)

    def test_si_falla_la_contrasena_se_informa_que_lo_demas_quedo(self):
        self.identities.set_password.side_effect = HTTPException(status_code=503, detail="sin permiso")

        self.assertEqual(code(self, 503, self.access.update_user, SUPER, "u-ana", email=NEW, password=VALID), "PASSWORD_NOT_SET")
        self.assertEqual(self.email_of(), NEW)


class SetPassword(Base):
    def test_borra_y_vuelve_a_crear_sin_clave_web(self):
        gateway = IdentityGateway(session=mock.Mock(), token_provider=lambda: "t")
        calls = []

        def post(url, **kwargs):
            calls.append(url.rsplit("/", 1)[-1])
            body = {"users": [{"localId": "viejo"}]} if url.endswith(":lookup") else {}

            return mock.Mock(status_code=200, json=lambda: body)

        gateway.session.post.side_effect = post

        with mock.patch.object(type(settings), "sign_in_providers", new_callable=mock.PropertyMock, return_value=["password"]), \
                mock.patch.object(settings, "firebase_web_api_key", ""):
            gateway.set_password(NEW, VALID)

            self.assertEqual(calls, ["accounts:lookup", "accounts:delete", "accounts"])
            calls.clear()

            with self.assertRaises(HTTPException):
                gateway.set_password(NEW, "corta")

        self.assertEqual(calls, [], "una contrasena invalida no borra la cuenta")
