"""CAT-LOOKUP etapa 6: contratos HTTP de las rutas de referencias a traves de la aplicacion ASGI real (enrutado, verbos, autorizacion, serializacion y forma de los errores), con el mundo
simulado de la etapa 3 (SQLite; NO es BigQuery) y sin red. Sin dependencias nuevas: usa el cliente ASGI minimo de test_authorization.

    python -m unittest tests.test_reference_stage6_http -v          (desde backend/, con PYTHONPATH=tests)
"""

import asyncio
import json
import unittest
from unittest import mock

from reference_stage3_world import ORG, StageThreeBase
from test_authorization import arequest

from app.config import settings
from app.main import app
from app.services import reference_dimensions as rd
from app.services.catalog_service import catalog_service
from app.utils import authorization
from app.utils.auth import get_current_user


def person(role: str) -> dict:
    return {"usuario_id": f"u-{role}", "email": f"{role}@example.test", "nombre": role, "activo": True, "is_super_admin": role == "SUPER_ADMIN", "roles": [{"organizacion_id": ORG, "rol": role}], "catalog_grants": []}


class Http(StageThreeBase):
    def setUp(self):
        super().setUp()
        self.clients, self.branches, self.target = self.scenario()
        self.sync(self.target)
        self.role = "ADMIN"
        app.dependency_overrides[get_current_user] = lambda: person(self.role)
        self.addCleanup(app.dependency_overrides.pop, get_current_user, None)
        scope = mock.patch.object(authorization, "catalog_scope", lambda who, org: {self.clients, self.branches, self.target})

        scope.start()
        self.addCleanup(scope.stop)
        organization = mock.patch.object(catalog_service, "get_catalog_organization_id", lambda catalog_id: ORG)

        organization.start()
        self.addCleanup(organization.stop)
        self.addCleanup(lambda: [rd.unregister_consumer(name) for name in list(rd.consumers())])

    def call(self, method, path, role="ADMIN", body=None):
        self.role = role
        status, headers, payload = asyncio.run(arequest(method, path, headers=[("content-type", "application/json")], body=json.dumps(body).encode() if body is not None else b""))

        return status, headers, json.loads(payload) if payload else None

    def test_referencias_entrantes_contrato(self):
        status, headers, body = self.call("GET", f"/catalogs/{self.clients}/references")

        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        self.assertEqual(set(body), {"total", "data"})
        self.assertEqual(set(body["data"][0]), {"catalogo_id", "nombre", "campo_id", "nombre_campo", "activo"})

    def test_referencias_entrantes_con_consumidores_solo_conteo(self):
        rd.register_consumer("objetivos", lambda catalog_id: 3)
        _, _, body = self.call("GET", f"/catalogs/{self.clients}/references")

        self.assertEqual(body["consumidores"], [{"nombre": "objetivos", "total": 3}])

    def test_un_consumidor_roto_responde_503_con_codigo_estable(self):
        rd.register_consumer("objetivos", lambda catalog_id: 1 / 0)
        status, _, body = self.call("GET", f"/catalogs/{self.clients}/references")

        self.assertEqual((status, body["detail"]["code"]), (503, "REFERENCE_STATE_UNAVAILABLE"))
        self.assertNotIn("division", json.dumps(body))

    def test_permisos_por_rol_en_http(self):
        campo = self.w.field(self.target, "cliente")["campo_id"]

        for role, options, incoming, key in (("VIEWER", 403, 403, 403), ("EDITOR", 200, 403, 403), ("ADMIN", 200, 200, None), ("SUPER_ADMIN", 200, 200, None)):
            with self.subTest(role):
                self.assertEqual(self.call("GET", f"/catalogs/{self.target}/fields/{campo}/reference-options", role)[0], options)
                self.assertEqual(self.call("GET", f"/catalogs/{self.clients}/references", role)[0], incoming)

                if key == 403:
                    self.assertEqual(self.call("PUT", f"/catalogs/{self.clients}/reference-key", role, {"campo_id": None})[0], 403)

    def test_opciones_forma_y_limites(self):
        campo = self.w.field(self.target, "cliente")["campo_id"]
        status, _, body = self.call("GET", f"/catalogs/{self.target}/fields/{campo}/reference-options?limit=20", "EDITOR")

        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"data", "siguiente"})
        self.assertEqual(set(body["data"][0]), {"llave", "presentacion"})
        self.assertEqual(self.call("GET", f"/catalogs/{self.target}/fields/{campo}/reference-options?cursor=%%%", "EDITOR")[0], 400)

    def test_cuerpo_invalido_de_la_llave_es_400_con_codigo(self):
        status, _, body = self.call("PUT", f"/catalogs/{self.clients}/reference-key", "ADMIN", {"otro": 1})

        self.assertEqual((status, body["detail"]["code"]), (400, "REFERENCE_KEY_REQUEST_INVALID"))

    def test_con_la_funcion_apagada_las_rutas_responden_404_estable_y_el_esquema_no_anuncia_nada(self):
        with mock.patch.object(settings, "reference_keys_enabled", False):
            campo = self.w.field(self.target, "cliente")["campo_id"]
            status, _, body = self.call("PUT", f"/catalogs/{self.clients}/reference-key", "ADMIN", {"campo_id": None})
            options = self.call("GET", f"/catalogs/{self.target}/fields/{campo}/reference-options", "EDITOR")
            _, _, schema = self.call("GET", f"/catalogs/{self.target}/schema")

        self.assertEqual((status, body["detail"]["code"]), (404, "REFERENCE_KEYS_DISABLED"))
        self.assertEqual((options[0], options[2]["detail"]["code"]), (404, "REFERENCE_KEYS_DISABLED"))
        self.assertNotIn("reference_keys", json.dumps(schema.get("capabilities", {})))
        self.assertFalse([field for field in schema["fields"] if field.get("es_referencia")])

    def test_esquema_con_la_funcion_encendida_por_rol(self):
        _, _, admin = self.call("GET", f"/catalogs/{self.target}/schema", "ADMIN")
        _, _, viewer = self.call("GET", f"/catalogs/{self.target}/schema", "VIEWER")

        self.assertTrue(admin["capabilities"]["reference_keys"])
        self.assertTrue(any(field.get("referencia") for field in admin["fields"]))
        self.assertTrue(any(field.get("es_referencia") for field in viewer["fields"]))
        self.assertFalse(any("referencia" in field or "clave_referencia" in field for field in viewer["fields"]))


if __name__ == "__main__":
    unittest.main()
