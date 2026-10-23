"""Gate de acceso a la plataforma: Firebase valido + dominio permitido NO bastan; hace falta autorizacion efectiva en Catalog Manager.

Complementa A-02 (identidad) y A-17 (autorizacion por organizacion). Sin red: tokens firmados con una clave de prueba y BigQuery simulado.

    python -m unittest discover -s tests -v
"""

import re
import unittest
from pathlib import Path
from unittest import mock

from test_auth_security import (
    DOMAIN,
    FORBIDDEN_DETAIL,
    AuthBase,
    FakeClient,
    FakeJob,
    call_api,
    catalog_service,
    make_token,
    mod,
    organizations_routes,
    user_row,
)

from app.services.platform_access import has_platform_access
from app.utils.cache import invalidate_user_access

ROOT = Path(__file__).resolve().parents[2]
ADMIN_EMAIL = f"jefe@{DOMAIN}"


def role(org="orgA", rol="ADMIN"):
    return {"organizacion_id": org, "rol": rol}


class AccessRule(unittest.TestCase):
    """La regla pura, sin identidad ni red."""

    def test_super_admin_entra_sin_organizaciones(self):
        self.assertTrue(has_platform_access({"is_super_admin": True, "roles": []}))

    def test_admin_entra_sin_catalogos_asignados(self):
        for rol in ("ADMIN", "admin"):
            with self.subTest(rol=rol):
                self.assertTrue(has_platform_access({"is_super_admin": False, "roles": [role(rol=rol)]}))
                self.assertTrue(has_platform_access({"is_super_admin": False, "roles": [role(rol=rol)], "catalog_grants": []}))

    def test_viewer_y_editor_necesitan_al_menos_un_catalogo_en_esa_organizacion(self):
        grant = {"organizacion_id": "orgA", "catalogo_id": "c1"}

        for rol in ("VIEWER", "EDITOR", "viewer"):
            with self.subTest(rol=rol):
                self.assertFalse(has_platform_access({"is_super_admin": False, "roles": [role(rol=rol)]}))
                self.assertFalse(has_platform_access({"is_super_admin": False, "roles": [role(rol=rol)], "catalog_grants": []}))
                self.assertTrue(has_platform_access({"is_super_admin": False, "roles": [role(rol=rol)], "catalog_grants": [grant]}))

    def test_un_catalogo_de_otra_organizacion_o_sin_id_no_cuenta(self):
        for grants in ([{"organizacion_id": "orgB", "catalogo_id": "c1"}], [{"organizacion_id": "orgA", "catalogo_id": ""}],
                       [{"organizacion_id": "orgA"}], [{}]):
            with self.subTest(grants=grants):
                self.assertFalse(has_platform_access({"is_super_admin": False, "roles": [role(rol="VIEWER")], "catalog_grants": grants}))

    def test_un_catalogo_asignado_nunca_sustituye_el_rol_de_organizacion(self):
        user = {"is_super_admin": False, "roles": [], "catalog_grants": [{"organizacion_id": "orgA", "catalogo_id": "c1"}]}

        self.assertFalse(has_platform_access(user))

    def test_el_acceso_a_una_organizacion_no_se_hereda_a_otra(self):
        user = {"is_super_admin": False, "roles": [role("orgA", "VIEWER"), role("orgB", "VIEWER")],
                "catalog_grants": [{"organizacion_id": "orgB", "catalogo_id": "c9"}]}

        self.assertTrue(has_platform_access(user))                       # orgB si tiene catalogo
        user["roles"] = [role("orgA", "VIEWER")]
        self.assertFalse(has_platform_access(user))
    def test_sin_roles_no_entra(self):
        for roles in ([], None):
            self.assertFalse(has_platform_access({"is_super_admin": False, "roles": roles}))

        self.assertFalse(has_platform_access({}))

    def test_roles_invalidos_no_conceden_acceso(self):
        for roles in ([role(rol="OWNER")], [role(rol="")], [role(rol=None)], [role(org="", rol="ADMIN")], [role(org=None)], [{}]):
            with self.subTest(roles=roles):
                self.assertFalse(has_platform_access({"is_super_admin": False, "roles": roles}))

    def test_is_super_admin_debe_ser_exactamente_true(self):
        for value in ("true", 1, "SUPER_ADMIN", None):
            self.assertFalse(has_platform_access({"is_super_admin": value, "roles": []}))

    def test_el_403_es_unico_y_sin_detalle_interno(self):
        error = mod.forbidden()

        self.assertEqual(error.status_code, 403)
        self.assertEqual(error.detail, FORBIDDEN_DETAIL)
        self.assertEqual(set(error.detail), {"code", "message"})
        self.assertEqual(error.detail["code"], "ACCESS_NOT_AUTHORIZED")
        self.assertEqual(error.detail["message"], "Tu cuenta no tiene acceso autorizado a Catalog Manager.")
        error.detail["code"] = "otro"
        self.assertEqual(mod.forbidden().detail["code"], "ACCESS_NOT_AUTHORIZED")      # cada 403 es una copia


class Gate(AuthBase):
    def denied(self, **overrides):
        error = self.assertStatus(403, **overrides)
        self.assertEqual(error.detail, FORBIDDEN_DETAIL)

        return error

    def test_token_invalido_es_401_no_403(self):
        self.assertStatus(401, token="aaa.bbb.ccc")
        self.assertStatus(401, email_verified=False)
        self.assertEqual(self.client.role_queries(), [])

    def test_usuario_inexistente_es_403_y_no_se_crea(self):
        self.client.users = []

        self.denied()

        self.assertEqual(self.client.users, [])
        self.assertNoWrites()
        self.assertEqual(self.client.role_queries(), [])

    def test_usuario_inactivo_es_403_aunque_tenga_organizaciones(self):
        self.client.users = [user_row(activo=False)]
        self.client.roles = [role()]

        self.denied()

        self.assertEqual(self.client.role_queries(), [])

    def test_usuario_activo_sin_organizaciones_es_403(self):
        self.client.roles = []

        self.denied()

        self.assertNoWrites()

    def test_dominio_valido_no_otorga_acceso(self):
        self.client.roles = []
        self.client.users = [user_row(email=f"persona@{DOMAIN}")]

        self.denied(email=f"persona@{DOMAIN}")

    def test_usuario_activo_con_una_organizacion_entra(self):
        for rol in ("VIEWER", "EDITOR", "ADMIN"):
            with self.subTest(rol=rol):
                self.client.roles = [role(rol=rol)]
                self.client.grants = [{"organizacion_id": "orgA", "catalogo_id": "c1"}] if rol != "ADMIN" else []

                user = self.resolve(sub=f"uid-{rol}")

                self.assertEqual(user["roles"], [role(rol=rol)])
                self.assertFalse(user["is_super_admin"])

    def test_viewer_y_editor_con_organizacion_pero_sin_catalogos_son_403(self):
        for rol in ("VIEWER", "EDITOR"):
            with self.subTest(rol=rol):
                self.client.roles = [role(rol=rol)]
                self.client.grants = []

                self.denied(sub=f"uid-{rol}")

    def test_admin_no_consulta_catalogos_asignados(self):
        self.client.roles = [role(rol="ADMIN")]

        self.resolve()

        self.assertNotIn(("SELECT", "grants"), self.client.queries)

    def test_viewer_si_los_consulta_una_vez_y_se_cachea(self):
        self.client.roles = [role(rol="VIEWER")]
        self.client.grants = [{"organizacion_id": "orgA", "catalogo_id": "c1"}]
        token = make_token()

        self.resolve(token)
        self.resolve(token)

        self.assertEqual(self.client.queries.count(("SELECT", "grants")), 1)
    def test_admin_activo_entra(self):
        self.client.roles = [role("orgA", "ADMIN"), role("orgB", "ADMIN")]

        self.assertEqual(len(self.resolve()["roles"]), 2)

    def test_super_admin_entra_con_cero_organizaciones(self):
        self.set_setting("super_admin_emails", ADMIN_EMAIL)
        self.client.users = [user_row(email=ADMIN_EMAIL, usuario_id="sa1")]
        self.client.roles = []

        user = self.resolve(email=ADMIN_EMAIL)

        self.assertTrue(user["is_super_admin"])
        self.assertEqual(user["roles"], [])

    def test_super_admin_nuevo_sigue_autocreandose_y_entra(self):
        self.set_setting("super_admin_emails", ADMIN_EMAIL)
        self.client.users = []
        self.client.roles = []

        user = self.resolve(email=ADMIN_EMAIL)

        self.assertTrue(user["is_super_admin"])
        self.assertEqual([w[0] for w in self.client.writes], ["INSERT"])

    def test_super_admin_inactivo_sigue_bloqueado(self):
        self.set_setting("super_admin_emails", ADMIN_EMAIL)
        self.client.users = [user_row(email=ADMIN_EMAIL, activo=False)]

        self.denied(email=ADMIN_EMAIL)

    def test_el_rechazo_no_se_cachea_y_se_puede_reintentar_al_recibir_acceso(self):
        token = make_token()
        self.client.roles = []
        self.assertStatus(403, token=token)

        self.client.roles = [role()]

        self.assertEqual(len(self.resolve(token)["roles"]), 1)

    def test_organizacion_inactiva_no_cuenta_como_acceso_efectivo(self):
        recorded = []

        class Recording(FakeClient):
            def query(inner, sql, job_config=None):          # noqa: N805
                recorded.append(sql)

                return super().query(sql, job_config)

        self.client.__class__ = Recording
        self.client.roles = []

        self.denied()

        sql = " ".join(next(s for s in recorded if "usuario_organizacion" in s).split())
        self.assertRegex(sql, r"JOIN `[^`]*\.organizaciones` o ON o\.organizacion_id = uo\.organizacion_id")
        self.assertIn("uo.activo = TRUE", sql)
        self.assertIn("o.activo = TRUE", sql)


class RevocationFakeClient(FakeClient):
    """Revocar el vinculo vacia los roles, como lo haria el UPDATE real."""

    def query(self, sql, job_config=None):
        if sql.strip().upper().startswith("UPDATE") and "USUARIO_ORGANIZACION`" in sql.upper():
            self.queries.append(("UPDATE", "roles"))
            self.writes.append(("UPDATE", {}))
            self.roles = []
            job = FakeJob()
            job.num_dml_affected_rows = 1

            return job

        return super().query(sql, job_config)


class RevocationInvalidatesAccess(AuthBase):
    def setUp(self):
        super().setUp()
        self.client = RevocationFakeClient(users=[user_row()], roles=[role()])
        patcher = mock.patch.object(mod.bigquery_service, "client", self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_revocar_la_ultima_organizacion_corta_el_acceso_en_la_siguiente_peticion(self):
        token = make_token()

        self.assertEqual(len(self.resolve(token)["roles"]), 1)
        queries = len(self.client.queries)
        self.resolve(token)
        self.assertEqual(len(self.client.queries), queries, "mientras no se revoque, sale del cache (TTL 60 s)")

        self.client.roles = []                                  # el cambio de permisos ya ocurrio en la base
        invalidate_user_access()                                # @invalidates_users hace exactamente esto tras cada cambio de accesos

        error = self.assertStatus(403, token=token)
        self.assertEqual(error.detail, FORBIDDEN_DETAIL)

    def test_sin_invalidar_la_cache_el_acceso_persistiria_hasta_el_ttl(self):
        # Control: demuestra que la prueba anterior depende de la invalidacion y no de otra cosa.
        token = make_token()
        self.resolve(token)
        self.client.roles = []                                 # cambio hecho "por fuera": otra instancia o BigQuery directo

        self.assertEqual(len(self.resolve(token)["roles"]), 1)

    def test_la_invalidacion_local_y_la_limitacion_multi_replica_estan_documentadas(self):
        text = (ROOT / "docs" / "acceso-plataforma.md").read_text(encoding="utf-8")

        for needle in ("ACCESS_NOT_AUTHORIZED", "60 s", "invalidates_users", "réplica", "usuario_catalogo"):
            self.assertIn(needle, text)


class GateOverHttp(AuthBase):
    """Vista de la app ASGI real: una identidad sin autorizacion no recibe datos de ninguna ruta."""

    def setUp(self):
        super().setUp()
        self.calls = []
        patchers = [
            mock.patch.object(catalog_service, "get_catalogs", lambda org, activo=True: self.calls.append("catalogs") or [{"catalogo_id": "c1"}]),
            mock.patch.object(organizations_routes.bigquery_service, "query_to_list",
                              lambda q: self.calls.append("orgs") or [{"organizacion_id": "orgA", "nombre": "A"}]),
        ]

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def endpoints(self, token):
        return [call_api("/auth/me", token), call_api("/organizations", token), call_api("/catalogs", token, query="organization_id=orgA")]

    def test_sin_organizaciones_todas_las_rutas_responden_el_mismo_403_sin_datos(self):
        self.client.roles = []

        for status, body in self.endpoints(make_token()):
            self.assertEqual(status, 403)
            self.assertEqual(body, {"detail": FORBIDDEN_DETAIL})

        self.assertEqual(self.calls, [])

    def test_el_cuerpo_del_403_no_revela_infraestructura(self):
        self.client.roles = []

        _, body = call_api("/auth/me", make_token())
        text = repr(body).lower()

        for word in ("dataset", "project", "base-maestra", "select", "traceback", "ftp", "bigquery", "rol", "organizacion"):
            self.assertNotIn(word, text)

    def test_con_organizacion_las_rutas_funcionan_igual_que_antes(self):
        for status, _ in self.endpoints(make_token()):
            self.assertEqual(status, 200)


class Docs(unittest.TestCase):
    def test_la_regla_esta_escrita_en_un_solo_modulo(self):
        source = (ROOT / "backend" / "app" / "services" / "auth_service.py").read_text(encoding="utf-8")

        self.assertEqual(len(re.findall(r"has_platform_access\(", source)), 1)
        for path in (ROOT / "backend" / "app" / "routes").glob("*.py"):
            self.assertNotIn("has_platform_access", path.read_text(encoding="utf-8"), path.name)


if __name__ == "__main__":
    unittest.main()
