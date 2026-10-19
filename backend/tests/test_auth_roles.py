"""Asignacion de roles, incluido el pre-registro de personas que aun no han
iniciado sesion. No toca BigQuery: se usa un cliente falso.

    python -m unittest discover -s tests -v
"""

import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.services import auth_service as mod
    from app.services.auth_service import auth_service
    from app.utils import cache


class FakeJob:
    def __init__(self, rows=None):
        self._rows = rows or []
        self.num_dml_affected_rows = 1

    def result(self):
        return self._rows


class FakeClient:
    """Responde a los SELECT segun el estado que se le indique y registra los
    INSERT / UPDATE."""

    def __init__(self, users=None, roles=None):
        self.users = users if users is not None else []
        self.roles = roles if roles is not None else []
        self.writes = []

    def query(self, sql, job_config=None):
        params = {}

        if job_config is not None:
            params = {
                p.name: p.value for p in job_config.query_parameters
            }

        head = sql.strip().upper()

        if head.startswith("SELECT"):
            if ".USUARIO_ORGANIZACION`" in sql.upper() and "FROM" in head:
                return FakeJob(self.roles)

            email = params.get("email")
            return FakeJob(
                [u for u in self.users if u["email"].lower() == email]
            )

        self.writes.append((head.split()[0], sql, params))

        if head.startswith("INSERT") and "USUARIOS" in head.split("(")[0]:
            self.users.append(
                {
                    "usuario_id": params["usuario_id"],
                    "email": params["email"],
                    "nombre": params["nombre"],
                    "activo": True,
                }
            )

        return FakeJob()

    def kinds(self):
        return [(k, "usuarios" if "usuarios`" in s and "usuario_organizacion`" not in s
                 else "usuario_organizacion") for k, s, _ in self.writes]


class RolesBase(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        patcher = mock.patch.object(mod.bigquery_service, "client", self.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        cache.user_cache.clear()


class AssignRole(RolesBase):
    def test_usuario_existente_recibe_el_rol_sin_crear_usuario(self):
        self.client.users = [
            {"usuario_id": "u1", "email": "ana@x.mx", "nombre": "Ana", "activo": True}
        ]

        result = auth_service.assign_role("org1", "ANA@x.mx", "editor")

        self.assertFalse(result["usuario_pendiente"])
        self.assertEqual(result["message"], "Rol asignado correctamente")
        self.assertEqual(
            self.client.kinds(), [("INSERT", "usuario_organizacion")]
        )

    def test_persona_que_nunca_inicio_sesion_se_pre_registra(self):
        result = auth_service.assign_role("org1", "  Nueva@Grupo.mx ", "viewer")

        self.assertTrue(result["usuario_pendiente"])
        self.assertIn("aun no ha iniciado sesion", result["message"])
        self.assertEqual(
            self.client.kinds(),
            [("INSERT", "usuarios"), ("INSERT", "usuario_organizacion")],
        )

        created = self.client.users[0]
        self.assertEqual(created["email"], "nueva@grupo.mx")
        self.assertEqual(created["nombre"], "nueva@grupo.mx")

    def test_el_pre_registro_y_el_rol_quedan_ligados_al_mismo_usuario(self):
        auth_service.assign_role("org1", "nueva@grupo.mx", "admin")

        user_id = self.client.users[0]["usuario_id"]
        role_insert = [w for w in self.client.writes if w[0] == "INSERT"][-1]
        self.assertEqual(role_insert[2]["usuario_id"], user_id)
        self.assertEqual(role_insert[2]["rol"], "ADMIN")
        self.assertEqual(role_insert[2]["organizacion_id"], "org1")

    def test_asignar_dos_veces_no_duplica_el_usuario(self):
        auth_service.assign_role("org1", "nueva@grupo.mx", "viewer")
        self.client.roles = []
        auth_service.assign_role("org2", "nueva@grupo.mx", "editor")

        self.assertEqual(len(self.client.users), 1)

    def test_correos_invalidos_se_rechazan_sin_escribir(self):
        for bad in ("", "sin-arroba", "a@b", "a b@c.mx", "@x.mx"):
            with self.assertRaises(HTTPException, msg=bad) as ctx:
                auth_service.assign_role("org1", bad, "viewer")

            self.assertEqual(ctx.exception.status_code, 400)

        self.assertEqual(self.client.writes, [])

    def test_rol_no_soportado_se_rechaza(self):
        with self.assertRaises(HTTPException):
            auth_service.assign_role("org1", "ana@x.mx", "SUPER_ADMIN")

        self.assertEqual(self.client.writes, [])

    def test_si_ya_tenia_rol_en_la_organizacion_se_actualiza(self):
        self.client.users = [
            {"usuario_id": "u1", "email": "ana@x.mx", "nombre": "Ana", "activo": True}
        ]
        self.client.roles = [{"usuario_organizacion_id": "uo1", "organizacion_id": "org1", "rol": "VIEWER"}]

        result = auth_service.assign_role("org1", "ana@x.mx", "ADMIN")

        self.assertEqual(result["message"], "Rol actualizado correctamente")
        self.assertEqual(self.client.kinds(), [("UPDATE", "usuario_organizacion")])

    def test_asignar_un_rol_vacia_el_cache_de_identificacion(self):
        cache.user_cache.set("token", {"roles": []})
        auth_service.assign_role("org1", "nueva@grupo.mx", "viewer")
        self.assertEqual(cache.user_cache.get("token"), (False, None))


class FirstLogin(RolesBase):
    def test_primer_inicio_de_sesion_completa_el_nombre(self):
        self.client.users = [
            {"usuario_id": "u9", "email": "nueva@grupo.mx",
             "nombre": "nueva@grupo.mx", "activo": True}
        ]

        user = auth_service.get_registered_user("nueva@grupo.mx")
        user = auth_service.complete_pending_name(user, "nueva@grupo.mx", "Laura Pérez")

        self.assertEqual(user["usuario_id"], "u9")
        self.assertEqual(user["nombre"], "Laura Pérez")
        kind, _, params = self.client.writes[0]
        self.assertEqual(kind, "UPDATE")
        self.assertEqual(params["nombre"], "Laura Pérez")
        self.assertEqual(params["usuario_id"], "u9")

    def test_un_usuario_con_nombre_real_no_se_toca(self):
        self.client.users = [
            {"usuario_id": "u1", "email": "ana@x.mx", "nombre": "Ana", "activo": True}
        ]

        user = auth_service.get_registered_user("ana@x.mx")
        user = auth_service.complete_pending_name(user, "ana@x.mx", "Otro Nombre")

        self.assertEqual(user["nombre"], "Ana")
        self.assertEqual(self.client.writes, [])

    def test_si_google_no_trae_nombre_no_se_actualiza(self):
        self.client.users = [
            {"usuario_id": "u9", "email": "nueva@grupo.mx",
             "nombre": "nueva@grupo.mx", "activo": True}
        ]

        user = auth_service.get_registered_user("nueva@grupo.mx")
        auth_service.complete_pending_name(user, "nueva@grupo.mx", "nueva@grupo.mx")

        self.assertEqual(self.client.writes, [])

    def test_usuario_desconocido_ya_no_se_crea_al_iniciar_sesion(self):
        # A-02: la auto-creacion se eliminó; solo un administrador registra usuarios.
        self.assertIsNone(auth_service.get_registered_user("otra@x.mx"))
        self.assertEqual(self.client.writes, [])


if __name__ == "__main__":
    unittest.main()
