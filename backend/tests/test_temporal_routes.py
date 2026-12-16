"""Rutas del historial por vigencia (H-B): permisos, delegacion en `temporal_service`, auditoria (exito sin valores y REJECTED con codigo estable), correccion de versiones cerradas y parametro `vigencia`.
Servicios y autorizacion SIMULADOS (sin red).

    python -m unittest discover -s tests -p "test_temporal_routes.py" -v
"""

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from test_import_security import user

from app.routes import catalogs as routes
from app.services import catalog_vigencia as vig
from app.services.audit_service import AuditAction, Outcome

CAT = "cat1"
ORG = "orgA"
ENT = "ent-1"


class Base(unittest.TestCase):
    historic = True
    role = "ADMIN"          # rol efectivo que devuelve la autorizacion (el permiso de historial se decide con el)

    def setUp(self):
        self.events, self.authorized, self.calls = [], [], []
        self.denied = set()
        self.temporal = mock.Mock()

        def authorize(current_user, catalog_id, permission, **kwargs):
            self.authorized.append(permission.value)

            if permission.value in self.denied:
                raise HTTPException(status_code=403, detail="No autorizado")

            return SimpleNamespace(organization_id=ORG, role=self.role, catalog={"catalogo_id": CAT, "organizacion_id": ORG, "modo_vigencia": "historico" if self.historic else "actual"})

        self.catalog_service = mock.Mock()
        self.catalog_service.get_catalog_fields.return_value = []          # VIEWER/EDITOR traducen nombres de columna: sin campos, nada que traducir
        self.catalog_service.get_catalog.return_value = {"catalogo_id": CAT, "organizacion_id": ORG, "modo_vigencia": "historico" if self.historic else "actual"}

        for patcher in (
            mock.patch.object(routes, "authorize_catalog", authorize),
            mock.patch.object(routes, "temporal_service", self.temporal),
            mock.patch.object(routes, "catalog_service", self.catalog_service),
            mock.patch.object(routes.audit_service, "event", lambda actor, action, **kw: self.events.append((action, kw))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def admin(self):
        return user("ADMIN")

    def last(self):
        return self.events[-1]


class CreateRecord(Base):
    def post(self, **data):
        return routes.create_catalog_record(CAT, data={"ID": "A1", "NOMBRE": "Ana", "AGENCIA": "Hermosillo", **data}, current_user=self.admin())

    def test_alta_de_entidad_con_fecha_efectiva_aparte_de_los_valores(self):
        self.temporal.create_entity.return_value = {"status": "ok", "entidad_id": ENT, "version": 1, "vigencia_desde": "2026-01-01"}
        result = self.post(fecha_efectiva="2026-01-01")

        self.assertEqual(result["entidad_id"], ENT)
        args = self.temporal.create_entity.call_args
        self.assertEqual(args.args[0], CAT)
        self.assertEqual(args.args[1], {"ID": "A1", "NOMBRE": "Ana", "AGENCIA": "Hermosillo"}, "la fecha efectiva no es un campo")
        self.assertEqual(args.args[3], "2026-01-01")
        self.assertEqual(self.authorized, ["WRITE_RECORDS"])

    def test_auditoria_de_exito_sin_valores_de_negocio(self):
        self.temporal.create_entity.return_value = {"status": "ok", "entidad_id": ENT, "version": 1, "vigencia_desde": "2026-01-01"}
        self.post()
        action, details = self.last()

        self.assertEqual(action, AuditAction.ENTITY_CREATED)
        self.assertEqual((details["organization_id"], details["catalog_id"]), (ORG, CAT))
        self.assertEqual(details["metadata"], {"entity_id": ENT, "version": 1, "effective_date": "2026-01-01"})
        self.assertNotIn("Hermosillo", json.dumps(details, default=str))

    def test_rechazo_se_audita_rejected_con_codigo_y_se_propaga(self):
        self.temporal.create_entity.side_effect = vig.TemporalRejection(vig.TEMPORAL_ENTITY_EXISTS)

        with self.assertRaises(vig.TemporalRejection):
            self.post()

        action, details = self.last()
        self.assertEqual((action, details["outcome"], details["status_code"]), (AuditAction.ENTITY_CREATED, Outcome.REJECTED, 409))
        self.assertEqual(details["metadata"], {"code": vig.TEMPORAL_ENTITY_EXISTS})

    def test_un_catalogo_normal_sigue_el_camino_de_siempre(self):
        self.historic = False
        self.catalog_service.get_catalog.return_value = {"catalogo_id": CAT, "modo_vigencia": "actual", "campo_nombre_imagen": None}
        self.catalog_service.create_record.return_value = {"status": "ok", "registro_id": "r1"}

        with mock.patch.object(routes, "validate_image_name_value", lambda *a: None):
            result = self.post()

        self.assertEqual(result["registro_id"], "r1")
        self.temporal.create_entity.assert_not_called()
        self.assertEqual(self.last()[0], AuditAction.CREATE_RECORD)


class Operations(Base):
    def test_nueva_vigencia(self):
        self.temporal.change.return_value = {"status": "ok", "entidad_id": ENT, "version": 3, "vigencia_desde": "2026-03-15", "changed_fields": ["AGENCIA"]}
        routes.create_entity_version(CAT, ENT, data={"fecha_efectiva": "2026-03-15", "expected_version": 2, "values": {"AGENCIA": "Nogales"}}, current_user=self.admin())

        self.assertEqual(self.temporal.change.call_args.args[:5], (CAT, ENT, {"AGENCIA": "Nogales"}, "2026-03-15", 2))
        self.assertEqual(self.authorized, ["WRITE_RECORDS"])
        action, details = self.last()
        self.assertEqual((action, details["metadata"]), (AuditAction.VERSION_CREATED, {"entity_id": ENT, "version": 3, "effective_date": "2026-03-15", "changed_fields": ["AGENCIA"]}))
        self.assertNotIn("Nogales", json.dumps(details, default=str))

    def test_baja(self):
        self.temporal.close.return_value = {"status": "ok", "entidad_id": ENT, "version": 3, "fecha_baja": "2026-06-30", "vigencia_hasta": "2026-07-01"}
        routes.close_entity(CAT, ENT, data={"fecha_baja": "2026-06-30", "expected_version": 3}, current_user=self.admin())

        action, details = self.last()
        self.assertEqual((action, details["metadata"]["effective_date"]), (AuditAction.VERSION_CLOSED, "2026-06-30"))

    def test_reingreso(self):
        self.temporal.reactivate.return_value = {"status": "ok", "entidad_id": ENT, "version": 4, "vigencia_desde": "2026-09-01"}
        routes.reactivate_entity(CAT, ENT, data={"fecha_inicio": "2026-09-01", "expected_version": 3, "values": {"GRUPO": "G2"}}, current_user=self.admin())

        self.assertEqual(self.temporal.reactivate.call_args.args[3], 3)
        self.assertEqual(self.last()[0], AuditAction.ENTITY_REACTIVATED)

    def test_cada_rechazo_se_audita_con_la_entidad_y_el_codigo(self):
        cases = (
            (routes.create_entity_version, "change", AuditAction.VERSION_CREATED, {"fecha_efectiva": "2026-03-15", "expected_version": 1}),
            (routes.close_entity, "close", AuditAction.VERSION_CLOSED, {"fecha_baja": "2026-03-15", "expected_version": 1}),
            (routes.reactivate_entity, "reactivate", AuditAction.ENTITY_REACTIVATED, {"fecha_inicio": "2026-03-15", "expected_version": 1}),
        )

        for route, method, action, body in cases:
            with self.subTest(route=route.__name__):
                self.events.clear()
                getattr(self.temporal, method).side_effect = vig.TemporalRejection(vig.TEMPORAL_VERSION_CONFLICT)

                with self.assertRaises(vig.TemporalRejection):
                    route(CAT, ENT, data=body, current_user=self.admin())

                recorded, details = self.last()
                self.assertEqual((recorded, details["outcome"], details["status_code"]), (action, Outcome.REJECTED, 409))
                self.assertEqual(details["metadata"], {"code": vig.TEMPORAL_VERSION_CONFLICT, "entity_id": ENT})

    def test_el_error_de_serializacion_se_audita_con_su_propio_codigo(self):
        self.temporal.change.side_effect = vig.TemporalRejection(vig.TEMPORAL_SERIALIZATION_CONFLICT)

        with self.assertRaises(vig.TemporalRejection):
            routes.create_entity_version(CAT, ENT, data={"expected_version": 1}, current_user=self.admin())

        self.assertEqual(self.last()[1]["metadata"]["code"], vig.TEMPORAL_SERIALIZATION_CONFLICT)

    def test_el_historial_requiere_leer_y_delega(self):
        self.temporal.history.return_value = {"entidad_id": ENT, "versiones": []}

        self.assertEqual(routes.get_entity_history(CAT, ENT, current_user=user("VIEWER"))["entidad_id"], ENT)
        self.assertEqual(self.authorized, ["READ"])
        self.assertEqual(self.events, [], "una lectura no se audita")

    def test_el_permiso_denegado_no_ejecuta_nada(self):
        self.denied = {"WRITE_RECORDS"}

        for route, body in ((routes.create_entity_version, {}), (routes.close_entity, {}), (routes.reactivate_entity, {})):
            with self.assertRaises(HTTPException) as caught:
                route(CAT, ENT, data=body, current_user=user("VIEWER"))

            self.assertEqual(caught.exception.status_code, 403)

        for method in ("change", "close", "reactivate"):
            getattr(self.temporal, method).assert_not_called()

        self.assertEqual(self.events, [])


class Correction(Base):
    def put(self, data, role="EDITOR"):
        return routes.update_catalog_record(CAT, "r2", data=data, current_user=user(role))

    def classified(self, closed):
        return {"ctx": {}, "row": {}, "closed": closed, "changed": ["NOMBRE"], "data": {"NOMBRE": "x"}}

    def test_version_vigente_solo_exige_escritura_normal(self):
        self.temporal.classify_correction.return_value = self.classified(False)
        self.temporal.correct.return_value = {"status": "ok", "registro_id": "r2", "version": 2, "entidad_id": ENT, "changed_fields": ["NOMBRE"]}
        self.put({"NOMBRE": "x"})

        self.assertEqual(self.authorized, ["WRITE_RECORDS"])
        action, details = self.last()
        self.assertEqual((action, details["metadata"]), (AuditAction.VERSION_CORRECTED, {"entity_id": ENT, "version": 2, "changed_fields": ["NOMBRE"]}))
        self.assertNotIn("x", json.dumps(details["metadata"].get("changed_fields")) .replace("NOMBRE", ""))

    def test_version_cerrada_escala_a_manage_catalog(self):
        self.temporal.classify_correction.return_value = self.classified(True)
        self.temporal.correct.return_value = {"status": "ok", "registro_id": "r1", "version": 1, "entidad_id": ENT, "changed_fields": ["NOMBRE"]}
        self.put({"NOMBRE": "x"}, "ADMIN")

        self.assertEqual(self.authorized, ["WRITE_RECORDS", "MANAGE_CATALOG"])

    def test_un_editor_no_corrige_una_version_cerrada(self):
        self.denied = {"MANAGE_CATALOG"}
        self.temporal.classify_correction.return_value = self.classified(True)

        with self.assertRaises(HTTPException) as caught:
            self.put({"NOMBRE": "x"})

        self.assertEqual(caught.exception.status_code, 403)
        self.temporal.correct.assert_not_called()
        self.assertEqual([e for e in self.events if e[0] == AuditAction.VERSION_CORRECTED], [])

    def test_cambiar_un_campo_versionado_se_audita_rechazado_y_no_escribe(self):
        self.temporal.classify_correction.side_effect = vig.TemporalRejection(vig.TEMPORAL_VERSION_REQUIRED)

        with self.assertRaises(vig.TemporalRejection):
            self.put({"AGENCIA": "x"})

        action, details = self.last()
        self.assertEqual((action, details["outcome"], details["metadata"]), (AuditAction.VERSION_CORRECTED, Outcome.REJECTED, {"code": vig.TEMPORAL_VERSION_REQUIRED}))
        self.temporal.correct.assert_not_called()

    def test_sin_cambios_no_se_audita(self):
        self.temporal.classify_correction.return_value = self.classified(False)
        self.temporal.correct.return_value = {"status": "ok", "changed_fields": []}
        self.put({"NOMBRE": "Ana"})

        self.assertEqual(self.events, [])


class ConfigAndCatalog(Base):
    def test_configuracion_exige_manage_fields_y_audita_conteos_sin_nombres(self):
        self.catalog_service.set_vigencia_config.return_value = {"clave_negocio": ["ID"], "versionado": ["AGENCIA", "GRUPO"]}
        routes.set_vigencia_config(CAT, data={"clave_negocio": ["ID"], "versionado": ["AGENCIA", "GRUPO"]}, current_user=self.admin())

        self.assertEqual(self.authorized, ["MANAGE_FIELDS"])
        action, details = self.last()
        self.assertEqual((action, details["metadata"]), (AuditAction.SET_VIGENCIA_CONFIG, {"key_count": 1, "versioned_count": 2}))

    def test_configuracion_rechazada(self):
        self.catalog_service.set_vigencia_config.side_effect = vig.TemporalRejection(vig.TEMPORAL_CONFIGURATION_IMMUTABLE)

        with self.assertRaises(vig.TemporalRejection):
            routes.set_vigencia_config(CAT, data={"clave_negocio": ["ID"], "versionado": []}, current_user=self.admin())

        action, details = self.last()
        self.assertEqual((details["outcome"], details["metadata"]), (Outcome.REJECTED, {"code": vig.TEMPORAL_CONFIGURATION_IMMUTABLE}))

    def test_el_alta_del_catalogo_audita_el_modo(self):
        self.catalog_service.create_catalog.return_value = {"status": "ok", "catalogo_id": CAT, "tipo_catalogo": "normal", "modo_vigencia": "historico", "proyecto_bigquery": "p", "dataset_bigquery": "d"}

        with mock.patch.object(routes, "authorize_organization", lambda *a, **k: None):
            result = routes.create_catalog(data={"organizacion_id": ORG, "nombre": "APV", "tabla_bigquery": "apv", "modo_vigencia": "historico"}, current_user=self.admin())

        self.assertEqual(self.catalog_service.create_catalog.call_args.kwargs["modo_vigencia"], "historico")
        self.assertEqual(self.last()[1]["metadata"]["modo_vigencia"], "historico")
        self.assertNotIn("proyecto_bigquery", result)

    def test_un_modo_invalido_en_el_alta_se_audita_rejected(self):
        self.catalog_service.create_catalog.side_effect = vig.TemporalRejection(vig.TEMPORAL_OBJECTIVES_NOT_SUPPORTED)

        with mock.patch.object(routes, "authorize_organization", lambda *a, **k: None), self.assertRaises(vig.TemporalRejection):
            routes.create_catalog(data={"organizacion_id": ORG, "nombre": "x", "tabla_bigquery": "x", "tipo_catalogo": "objetivos", "modo_vigencia": "historico"}, current_user=self.admin())

        details = self.last()[1]
        self.assertEqual((details["outcome"], details["metadata"]["code"]), (Outcome.REJECTED, vig.TEMPORAL_OBJECTIVES_NOT_SUPPORTED))


class ListAndExport(Base):
    def test_listado_pasa_el_alcance(self):
        self.catalog_service.list_records_page.return_value = {"data": []}
        routes.get_catalog_records(CAT, vigencia="todos", current_user=user("VIEWER"))

        self.assertEqual(self.catalog_service.list_records_page.call_args.kwargs["vigencia"], "todos")

    def test_listado_sin_alcance_deja_que_el_servicio_decida(self):
        self.catalog_service.list_records_page.return_value = {"data": []}
        routes.get_catalog_records(CAT, current_user=user("VIEWER"))

        self.assertIsNone(self.catalog_service.list_records_page.call_args.kwargs["vigencia"])


if __name__ == "__main__":
    unittest.main()
