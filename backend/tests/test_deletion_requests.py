"""Vista global de solicitudes de borrado definitivo (solo SUPER_ADMIN)."""

import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.routes import admin
    from app.services.catalog_service import catalog_service
    from app.services import catalog_service as catalog_module
    from app.utils.auth import require_super_admin


class DeletionRequests(unittest.TestCase):
    def test_la_consulta_busca_solo_inactivos_con_borrado_solicitado_en_todas_las_organizaciones(self):
        captured = {}

        def fake_query_to_list(sql):
            captured["sql"] = sql
            return [{"catalogo_id": "c1", "organizacion_nombre": "Mena"}]

        with mock.patch.object(
            catalog_module.bigquery_service, "query_to_list", fake_query_to_list
        ):
            rows = catalog_service.list_deletion_requests()

        sql = captured["sql"]
        self.assertIn("c.activo = FALSE", sql)
        self.assertIn("c.borrado_solicitado = TRUE", sql)
        self.assertNotIn("organizacion_id =", sql.replace("o.organizacion_id = c.organizacion_id", ""),
                         "no debe filtrar por una organizacion")
        self.assertIn("LEFT JOIN", sql)
        self.assertEqual(rows[0]["catalogo_id"], "c1")

    def test_la_ruta_devuelve_total_y_datos(self):
        with mock.patch.object(
            catalog_service, "list_deletion_requests", lambda: [{"a": 1}, {"a": 2}]
        ):
            result = admin.list_deletion_requests()

        self.assertEqual(result, {"total": 2, "data": [{"a": 1}, {"a": 2}]})

    def test_el_router_exige_super_admin(self):
        dependencies = [d.dependency for d in admin.router.dependencies]
        self.assertIn(require_super_admin, dependencies)

    def test_un_usuario_sin_super_admin_recibe_403(self):
        with self.assertRaises(HTTPException) as ctx:
            require_super_admin({"is_super_admin": False, "roles": []})

        self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
