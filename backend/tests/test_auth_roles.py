"""Pre-registro de personas que aun no han iniciado sesion (primer inicio de sesion). Las concesiones de rol viven en el servicio central de accesos
(app/services/access_service.py; sus pruebas, en test_access_admin.py). No toca BigQuery: se usa un cliente falso.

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
