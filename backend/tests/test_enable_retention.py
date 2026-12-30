"""Activar «conservar registros dados de baja» en un catalogo ya creado."""

import unittest
from unittest import mock

from fastapi import HTTPException

import test_field_limits as base  # noqa: F401 - prepara el entorno y el cliente de BigQuery simulado
from app.services import reference_key_service as module
from app.services.catalog_service import catalog_service

ACTOR = {"usuario_id": "u", "email": "u@x.mx"}


class EnableRetentionTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {"catalogo_id": "c1", "organizacion_id": "o1", "activo": True, "tipo_catalogo": "normal", "modo_vigencia": "actual", "conserva_bajas": False,
                        "proteccion_estado": None, "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t"}
        self.fields = [{"campo_id": "1", "nombre_campo": "AUTO", "activo": True, "calculo": None}]
        self.steps = []
        self.physical = {"REGISTRO_ID": "STRING", "AUTO": "STRING"}
        service = module.reference_key_service

        for patcher in (
            mock.patch.object(module, "schema_present", lambda: True),
            mock.patch.object(service, "_catalog_state", lambda cid: dict(self.catalog)),
            mock.patch.object(service, "_fields", lambda cid: self.fields),
            mock.patch.object(service, "_ensure_controls", lambda *a: self.steps.append("controls")),
            mock.patch.object(service, "_query", lambda sql, params, **kw: self.steps.append(" ".join(sql.split())) or []),
            mock.patch.object(service, "_invalidate", lambda: None),
            mock.patch.object(catalog_service, "_fetch_table", lambda ref: object()),
            mock.patch.object(catalog_service, "_table_ref", lambda catalog: "p.d.t"),
            mock.patch.object(catalog_service, "_is_managed", lambda table, catalog: True),
            mock.patch.object(catalog_service, "_physical_types", lambda table: self.physical),
            mock.patch.object(module.bigquery_service, "execute_query", lambda sql: self.steps.append(sql)),
            mock.patch.object(module.audit_service, "event", lambda *a, **kw: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def enable(self):
        return module.reference_key_service.enable_retention("c1", ACTOR)

    def test_orden_controles_columnas_y_marca(self):
        self.assertFalse(self.enable()["sin_cambios"])
        self.assertEqual(self.steps[0], "controls")
        self.assertEqual(self.steps[1], "ALTER TABLE `p.d.t` ADD COLUMN IF NOT EXISTS `_activo` BOOL, ADD COLUMN IF NOT EXISTS `_fecha_baja` DATE")
        self.assertIn("SET conserva_bajas = TRUE, proteccion_estado = 'PROTEGIDO'", self.steps[2])

    def test_ya_activo_no_cambia_nada(self):
        self.catalog.update(conserva_bajas=True, proteccion_estado="PROTEGIDO")

        self.assertTrue(self.enable()["sin_cambios"])
        self.assertEqual(self.steps, [])

    def test_rechazos_no_escriben(self):
        for change in ({"tipo_catalogo": "objetivos"}, {"modo_vigencia": "historico"}, {"activo": False}):
            with self.subTest(change=change):
                original = dict(self.catalog)
                self.catalog.update(change)

                with self.assertRaises(HTTPException):
                    self.enable()

                self.catalog = original

        self.fields[0]["calculo"] = "{}"

        with self.assertRaises(HTTPException):
            self.enable()

        self.assertEqual(self.steps, [])


if __name__ == "__main__":
    unittest.main()
