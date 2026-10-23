"""A-11: el acceso SUPER_ADMIN se decide solo en el backend, con identidad ya validada.

Complementa test_auth_security (A-02), que ya cubre token invalido, proveedor, correo no
verificado, dominio, usuario inactivo y alta unica. Aqui solo lo que faltaba:

* la allowlist coincide EXACTO (nada de prefijos, sufijos, comodines ni subdominios);
* ningun dato que mande el cliente (claims propios del token, cabeceras, query) otorga rol;
* las rutas SUPER_ADMIN, vistas por la app ASGI real, dan 403 a todos menos al de la allowlist.

El MFA NO se implementa aqui: lo exige la cuenta Google (ver docs/mfa-administradores.md).

    python -m unittest discover -s tests -v
"""

import asyncio
import json
import unittest
from unittest import mock

from test_auth_security import (
    DOMAIN,
    AuthBase,
    make_token,
    user_row,
    cache,
    FORBIDDEN_DETAIL,
    MSG_UNAUTHENTICATED,
)

with mock.patch("google.cloud.bigquery.Client"):
    from app.main import app
    from app.services.catalog_service import catalog_service

ADMIN = f"jefe@{DOMAIN}"


def call(path, token=None, headers=(), query=""):
    request_headers = [(k.lower().encode(), v.encode()) for k, v in headers]

    if token is not None:
        request_headers.append((b"authorization", f"Bearer {token}".encode()))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "path": path, "raw_path": path.encode(), "query_string": query.encode(), "headers": request_headers,
        "scheme": "http", "server": ("test", 80), "client": ("127.0.0.1", 1), "root_path": "",
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))

    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")

    return status, json.loads(body or b"null")


class AllowlistIsExact(AuthBase):
    """Solo el correo completo de la allowlist (sin importar mayusculas ni espacios) es SUPER_ADMIN."""

    def setUp(self):
        super().setUp()
        self.set_setting("super_admin_emails", f" {ADMIN.upper()} ")

    def resolve_user(self, email):
        self.client.users = [user_row(email=email, usuario_id="x1")]
        cache.user_cache.clear()

        return self.resolve(email=email)

    def test_el_correo_exacto_es_super_admin_con_mayusculas_y_espacios(self):
        for variant in (ADMIN, ADMIN.upper(), f"  {ADMIN.title()}  "):
            with self.subTest(variant=variant):
                self.assertTrue(self.resolve_user(variant)["is_super_admin"])

    def test_coincidencias_parciales_no_son_super_admin(self):
        near = (
            f"x{ADMIN}",                       # prefijo extra en la parte local
            f"jefe2@{DOMAIN}",                 # parte local distinta
            f"jef@{DOMAIN}",                   # prefijo de la parte local
            f"jefe+admin@{DOMAIN}",            # alias con +
            f"jefe.@{DOMAIN}",
        )

        for email in near:
            with self.subTest(email=email):
                self.assertFalse(self.resolve_user(email)["is_super_admin"])

    def test_dominio_parecido_o_subdominio_es_403_aunque_la_parte_local_coincida(self):
        for email in (f"jefe@evil-{DOMAIN}", f"jefe@{DOMAIN}.evil.com", f"jefe@sub.{DOMAIN}", f"jefe@{DOMAIN[:-1]}"):
            with self.subTest(email=email):
                self.client.users = [user_row(email=email, usuario_id="x2")]

                self.assertStatus(403, email=email)

    def test_comodines_en_la_allowlist_no_otorgan_a_nadie(self):
        for wildcard in ("*", f"*@{DOMAIN}", f"%@{DOMAIN}", f".*@{DOMAIN}", DOMAIN, f"@{DOMAIN}"):
            with self.subTest(wildcard=wildcard):
                self.set_setting("super_admin_emails", wildcard)

                self.assertFalse(self.resolve_user(f"ana@{DOMAIN}")["is_super_admin"])
                self.assertFalse(self.resolve_user(ADMIN)["is_super_admin"])

    def test_allowlist_vacia_no_hay_super_admin(self):
        self.set_setting("super_admin_emails", "")

        self.assertFalse(self.resolve_user(ADMIN)["is_super_admin"])

    def test_estar_en_la_allowlist_no_exime_del_registro_activo(self):
        # Ya cubierto para inactivo (A-02); aqui: un usuario inactivo no gana acceso por rol global.
        self.client.users = [user_row(email=ADMIN, usuario_id="sa1", activo=False)]

        self.assertStatus(403, email=ADMIN)


class ClientCannotChooseItsRole(AuthBase):
    """Los roles se resuelven en el backend (allowlist + BigQuery); nada del cliente cuenta."""

    SPOOF_CLAIMS = {
        "role": "SUPER_ADMIN",
        "roles": ["SUPER_ADMIN", "ADMIN"],
        "is_super_admin": True,
        "super_admin": True,
        "admin": True,
        "superadmin": True,
        "mfa": True,
        "custom_claims": {"role": "SUPER_ADMIN"},
    }

    def test_claims_propios_en_un_token_firmado_no_otorgan_rol(self):
        # Aunque el token este bien firmado, solo importan firma, exp, aud, iss, proveedor,
        # correo verificado y dominio; los claims extra se ignoran.
        user = self.resolve(make_token(**self.SPOOF_CLAIMS))

        self.assertFalse(user["is_super_admin"])
        self.assertEqual(user["roles"], [{"organizacion_id": "orgA", "rol": "ADMIN"}])  # los de BigQuery

    def test_el_resultado_no_incluye_ningun_claim_de_mfa(self):
        user = self.resolve(make_token(**self.SPOOF_CLAIMS))

        self.assertEqual(set(user), {"usuario_id", "email", "nombre", "is_super_admin", "roles", "catalog_grants"})

    def test_cabeceras_y_query_con_rol_no_dan_acceso_a_rutas_super_admin(self):
        token = make_token()

        for headers, query in (
            ([("X-Role", "SUPER_ADMIN")], ""),
            ([("X-Super-Admin", "true"), ("X-User-Role", "SUPER_ADMIN")], ""),
            ([], "role=SUPER_ADMIN&is_super_admin=true&super_admin=1"),
        ):
            with self.subTest(headers=headers, query=query):
                status, body = call("/admin/deletion-requests", token, headers, query)

                self.assertEqual(status, 403)
                self.assertEqual(body, {"detail": "Requiere rol SUPER_ADMIN"})


class SuperAdminRoutes(AuthBase):
    """Las rutas exclusivas de SUPER_ADMIN, por la app ASGI real."""

    ROUTES = ("/admin/deletion-requests", "/users/organizations/orgA/roles")

    def setUp(self):
        super().setUp()
        self.set_setting("super_admin_emails", ADMIN)
        self.client.users = [user_row(email=ADMIN, usuario_id="sa1", nombre="Jefe"), user_row()]
        self.client.roles = [{"organizacion_id": "orgA", "rol": "ADMIN"}]

        patcher = mock.patch.object(catalog_service, "list_deletion_requests", lambda: [])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sin_token_es_401(self):
        for path in self.ROUTES:
            with self.subTest(path=path):
                status, body = call(path)

                self.assertEqual(status, 401)
                self.assertEqual(body, {"detail": MSG_UNAUTHENTICATED})

    def test_un_admin_de_organizacion_no_es_super_admin_y_recibe_403(self):
        token = make_token()      # ana@: ADMIN de orgA, no esta en la allowlist

        for path in self.ROUTES:
            with self.subTest(path=path):
                status, body = call(path, token)

                self.assertEqual(status, 403)
                self.assertEqual(body, {"detail": "Requiere rol SUPER_ADMIN"})

    def test_usuario_desconocido_o_de_otro_dominio_no_llega_a_la_ruta(self):
        for email, expected in ((f"nadie@{DOMAIN}", 403), ("jefe@gmail.com", 403)):
            with self.subTest(email=email):
                status, body = call("/admin/deletion-requests", make_token(email=email))

                self.assertEqual(status, expected)
                self.assertEqual(body, {"detail": FORBIDDEN_DETAIL})

    def test_el_super_admin_de_la_allowlist_pasa_la_autorizacion(self):
        status, body = call("/admin/deletion-requests", make_token(email=ADMIN))

        self.assertEqual(status, 200)
        self.assertEqual(body, {"total": 0, "data": []})


if __name__ == "__main__":
    unittest.main()
