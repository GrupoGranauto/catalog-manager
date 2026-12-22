"""CL-M3: toda escritura rechazada porque falta el control de referencias queda auditada, con el actor de la escritura y sin escribir datos. Sin red; datos sinteticos (mundo simulado de la etapa 2).

    python -m unittest discover -s tests -p "test_reference_control_audit.py" -v
"""

import asyncio
import json
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from google.api_core.exceptions import BadRequest
from starlette.exceptions import HTTPException as StarletteHTTPException

import test_reference_stage2_records as records
from reference_stage2_world import ORG, cid, fid
from test_authorization import arequest

from app.services import audit_service as audit_module
from app.services import image_journal as journal
from app.services import image_operations, record_idempotency
from app.services import reference_control as rc
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services import reference_rejection_audit as rejection_audit
from app.services.audit_service import audit_service
from app.services.auth_service import auth_service
from app.services.catalog_import_service import catalog_import_service
from app.services.catalog_service import catalog_service
from app.services.reference_key_service import reference_key_service
from app.services.temporal_service import temporal_service
from app.utils import validation_metrics
from app.utils import authorization

USER = "u-1"
O, D, H, P, H2 = cid(1), cid(2), cid(5), cid(7), cid(8)
ACTOR = {"usuario_id": USER, "email": "u@example.invalid", "is_super_admin": True, "activo": True, "roles": [], "catalog_grants": []}
SECRET = "VALOR-CAPTURADO-9137"                                      # un valor de negocio: nunca debe llegar a la auditoria


def control(catalog_id: str) -> str:
    return rc.control_for(rc.SCOPE_CATALOG, catalog_id).name


ORG_CONTROL = rc.control_for(rc.SCOPE_ORGANIZATION, ORG).name


class Audited(records.Scenario):
    """ORIGEN O y DESTINO D (etapa 2), mas un Historico H (origen), otro Historico H2 y un Normal protegido P con «conservar bajas»."""

    def _write_once(self, row, digest):
        """Como el job de id determinista de BigQuery: el mismo `digest` solo escribe una vez."""

        if digest not in self.once_digests:
            self.once_digests.add(digest)
            self.rows_written.append(row)

        return True

    def setUp(self):
        super().setUp()
        self.w.catalog(5, historic=True, key="codigo", extra=[("nombre", "STRING")])
        self.w.catalog(7, protected=True, conserva_bajas=True, extra=[("clave", "STRING"), ("nombre", "STRING")])
        self.w.catalog(8, historic=True, protected=True, extra=[("codigo", "STRING"), ("nombre", "STRING")])
        self.w.reference(D, H, "sucursal")
        self.w.fields.append(self.w._field(D, fid(290), "foto", "IMAGEN", 20))
        self.w.add(D, "d-1", descripcion="x", marca="A1", sucursal="S1")
        self.w.add(H, "e-1", codigo="S1", nombre="Centro", _vigencia_desde=date(2026, 1, 1))
        self.w.add(P, "p-1", clave="C1", nombre="Uno", _activo=True)
        self.w.add(P, "p-2", clave="C2", nombre="Dos", _activo=False)
        self.w.reserve(H, "S1", "S1")
        self.rows_written = []
        self.once_digests = set()
        world = self.w
        has_column = rg._has_column

        def versions(ctx, entidad_id):
            return [dict(row) for row in world.rows(ctx["catalog"]["catalogo_id"]) if row.get("_entidad_id") == entidad_id]

        for patcher in (
            mock.patch.object(audit_service, "_write", self.rows_written.append),
            mock.patch.object(audit_service, "_write_once", self._write_once),
            mock.patch.object(audit_module, "emit_archive", lambda row: None),
            mock.patch.object(temporal_service, "read_versions", versions),
            mock.patch.object(rg, "_has_column", lambda catalog, name: True if name == "_activo" and catalog.get("conserva_bajas") else has_column(catalog, name)),
            mock.patch("app.services.catalog_import_service.lookup_existing_keys", lambda *a, **k: {}),
            mock.patch.object(catalog_service, "table_exists", lambda catalog_id: True),
            mock.patch.object(catalog_service, "_sync_view_after_normal_field_change", lambda *a, **k: None),
            mock.patch.object(catalog_service, "_assert_type_change_allowed", lambda *a, **k: None),
            mock.patch.object(catalog_service, "_control_version", lambda *a, **k: 1),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def missing(self, *names):
        for name in names:
            self.assertIn(name, self.w.controls)
            self.w.controls.discard(name)

    def rejected(self, call) -> rk.ReferenceKeyRejection:
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            call()

        self.assertEqual((caught.exception.status_code, caught.exception.code), (409, rk.REFERENCE_CONTROL_MISSING))

        return caught.exception

    def assertEvent(self, row, catalog_id, resource, actor=USER):
        scope = "organization" if resource == ORG_CONTROL else "catalog"
        self.assertEqual(
            {key: row[key] for key in ("accion", "resultado", "codigo_estado", "usuario_id", "organizacion_id", "catalogo_id", "tipo_recurso", "recurso_id", "metadata")},
            {"accion": "REFERENCE_CONTROL_MISSING", "resultado": "REJECTED", "codigo_estado": 409, "usuario_id": actor, "organizacion_id": ORG, "catalogo_id": catalog_id,
             "tipo_recurso": "reference_control", "recurso_id": resource, "metadata": '{"scope":"%s"}' % scope},
        )
        self.assertEqual({row[key] for key in ("registro_id", "campo", "valor_anterior", "valor_nuevo")}, {None})
        self.assertNotIn(SECRET, json.dumps(row))


class EveryWritePoint(Audited):
    """Cada punto de escritura protegida: rechaza, no escribe nada, y el rechazo lleva lo necesario para UN evento con el control que falta."""

    def writes(self):
        contract = {"v": 1, "catalogo_id": O, "campo_llave_id": self.w.key_field(O)["campo_id"], "campo_presentacion_id": fid(102)}

        def field_with_reference():
            with mock.patch.object(catalog_service, "_fetch_table", lambda ref: None), mock.patch.object(rg, "prepare_reference_field",
                                                                                                         lambda *a, **k: (contract, self.w.catalogs[O], "STRING")):
                catalog_service.create_catalog_field(D, "otra", "Otra", "STRING", False, 40, referencia=contract, actor=ACTOR)

        csv = f"descripcion,marca,sucursal\n{SECRET},a1,s1\n".encode()
        ctx = lambda: temporal_service.context(H2)

        # nombre: (control ausente, catalogo escrito, escritura)
        return {
            "alta": (control(D), D, lambda: catalog_service.create_record(D, {"descripcion": SECRET, "marca": "A1"}, USER)),
            "alta_control_del_origen": (control(O), D, lambda: catalog_service.create_record(D, {"descripcion": SECRET, "marca": "A1"}, USER)),
            "edicion": (control(D), D, lambda: catalog_service.update_record(D, "d-1", {"descripcion": SECRET}, USER)),
            "borrado": (control(D), D, lambda: catalog_service.delete_record(D, "d-1")),
            "foto": (control(D), D, lambda: catalog_service.update_image_field(D, "d-1", "foto", "x.jpg", USER)),
            "baja": (control(P), P, lambda: catalog_service.deactivate_record(P, "p-1", USER)),
            "reactivacion": (control(P), P, lambda: catalog_service.reactivate_record(P, "p-2", USER)),
            "importacion": (control(D), D, lambda: catalog_import_service.import_records_into_catalog(D, "datos.csv", csv, USER)),
            "campo_referencia": (control(O), D, field_with_reference),
            "campo_referencia_organizacion": (ORG_CONTROL, D, field_with_reference),
            "cambio_de_tipo": (control(O), O, lambda: catalog_service.update_catalog_field(O, fid(102), "nombre", "INT64", False, 2)),
            "baja_de_campo": (control(O), O, lambda: catalog_service.deactivate_catalog_field(O, fid(102))),
            "vigencia": (control(H2), H2, lambda: catalog_service.set_vigencia_config(H2, ["codigo"], ["nombre"])),
            "desactivar_catalogo": (control(D), D, lambda: catalog_service.deactivate_catalog(D)),
            "desactivar_catalogo_organizacion": (ORG_CONTROL, D, lambda: catalog_service.deactivate_catalog(D)),
            "alta_historica": (control(H), H, lambda: temporal_service.create_entity(H, {"codigo": "S3", "nombre": SECRET}, USER, "2026-02-01")),
            "cierre_historico": (control(H), H, lambda: temporal_service.close(H, "e-1", "2026-06-30", 1, USER)),
            "importacion_historica": (control(H), H, lambda: temporal_service.import_entities(temporal_service.context(H), [{"codigo": "N1", "nombre": SECRET}], date(2026, 2, 1), USER)),
        }

    def test_cada_escritura_rechaza_sin_escribir_y_queda_identificada(self):
        controls = set(self.w.controls)

        for name, (resource, catalog_id, write) in self.writes().items():
            with self.subTest(name):
                self.w.controls = set(controls)
                self.missing(resource)
                before, commits = self.w.state(), self.w.commits
                self.rows_written.clear()

                rejection = self.rejected(write)

                self.assertEqual((self.w.state(), self.w.commits), (before, commits))        # ni datos, ni reservas, ni controles recreados
                self.assertEqual(self.rows_written, [])                                      # el servicio no audita por su cuenta: una sola fuente
                rejection_audit.record(ACTOR, rejection)
                rejection_audit.record(ACTOR, rejection)                                     # el mismo rechazo nunca se repite
                self.assertEqual(len(self.rows_written), 1)
                self.assertEvent(self.rows_written[0], catalog_id, resource)

    def test_alta_idempotente_el_error_del_job_protegido_tambien_identifica_el_control(self):
        self.missing(control(D))
        sql = f'{rg.PLAN_MARK}{json.dumps({"op": "insert", "catalog": D, "steps": []})}\nUPDATE `p.d.{control(D)}`; UPDATE `p.d.{control(O)}`;'
        message = f"Query error: Not found: Table proj-sim:ds_sim.{control(D)} was not found in location US at [5:1]"
        rejection = record_idempotency.script_rejection(SimpleNamespace(query=sql, error_result={"reason": "invalidQuery", "message": message}))

        rejection_audit.record(ACTOR, rejection)

        self.assertEqual(len(self.rows_written), 1)
        self.assertEvent(self.rows_written[0], D, control(D))

    def test_la_respuesta_no_lleva_el_contexto_de_auditoria(self):
        self.missing(control(D))
        rejection = self.rejected(lambda: catalog_service.create_record(D, {"marca": "A1"}, USER))

        self.assertEqual(rejection.detail, {"code": rk.REFERENCE_CONTROL_MISSING, "message": rk.MESSAGES[rk.REFERENCE_CONTROL_MISSING]})

    def test_otros_rechazos_y_escrituras_correctas_no_generan_el_evento(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            catalog_service.create_record(D, {"marca": "ZZ"}, USER)

        rejection_audit.record(ACTOR, caught.exception)
        catalog_service.create_record(D, {"marca": "A1"}, USER)

        self.assertEqual(self.rows_written, [])

    def test_fail_open_si_la_auditoria_o_la_lectura_fallan(self):
        self.missing(control(O))

        for target, name in ((audit_service, "_write"), (audit_service, "build_row"), (rc, "exists"), (catalog_service, "get_catalog_row_any_status")):
            with self.subTest(name):
                rejection = self.rejected(lambda: catalog_service.create_record(D, {"marca": "A1"}, USER))

                with mock.patch.object(target, name, side_effect=RuntimeError("sin servicio")):
                    self.assertIsNone(rejection_audit.record(ACTOR, rejection))

    def test_si_no_se_puede_saber_cual_falta_no_se_adivina(self):
        # Falta la FILA (nuestro RAISE, sin nombre de tabla), la escritura tomaba dos controles y no se pueden leer.
        sql = f"UPDATE `p.d.{control(O)}`; UPDATE `p.d.{control(D)}`;"
        rejection = rg.rejection_from_error(BadRequest(rk.REFERENCE_CONTROL_MISSING), sql, D)

        with mock.patch.object(rc, "exists", side_effect=RuntimeError("sin lectura")):
            rejection_audit.record(ACTOR, rejection)

        row = self.rows_written[0]
        self.assertEqual((row["catalogo_id"], row["recurso_id"], row["metadata"], row["resultado"]), (D, None, None, "REJECTED"))


class KeyServiceIsNotAuditedTwice(Audited):
    def test_activacion_y_retiro_conservan_su_unico_evento(self):
        self.missing(control(H2))

        rejection = self.rejected(lambda: reference_key_service.disable_protection(H2, ACTOR))
        rejection_audit.record(ACTOR, rejection)

        actions = [row["accion"] for row in self.rows_written]
        self.assertEqual(actions.count("REFERENCE_CONTROL_MISSING"), 1)
        self.assertEvent(self.rows_written[0], H2, control(H2))

    def test_control_que_desaparece_entre_la_comprobacion_y_la_transaccion(self):
        """Declarar y retirar la llave escriben con `run_transaction`, fuera de `reference_guard`."""

        self.missing(control(O))

        def transaction():
            client = mock.Mock()
            client.query.return_value.result.side_effect = BadRequest(rk.REFERENCE_CONTROL_MISSING)

            with mock.patch.object(rc.bigquery_service, "client", client):
                rc.run_transaction(f"UPDATE `p.d.{control(O)}`", [], organization_id=ORG, catalog_id=O)

        rejection = self.rejected(transaction)
        rejection_audit.record(ACTOR, rejection)

        self.assertEqual(len(self.rows_written), 1)
        self.assertEvent(self.rows_written[0], O, control(O))


class SwallowedRejections(Audited):
    """El renombrado de foto y la limpieza absorben el error: el evento sale ahi mismo, con el usuario de la operacion."""

    def setUp(self):
        super().setUp()
        self.operation = journal.Operation("op-1", journal.RENAME, ORG, D, "u-autor", "d-1", "h", "/r/", "/r/f/", "foto", "nuevo.jpg", anterior="viejo.jpg")
        self.w.rows(D)[0]["foto"] = "viejo.jpg"
        operations = {"take_over": lambda operation, **kwargs: operation, "move": lambda *a, **k: True, "release": lambda *a, **k: None,
                      "confirm": lambda commit, seat=None: rg.execute(commit.write["guarded"], commit.write["plain_config"])}

        for patcher in [mock.patch.object(journal, name, value) for name, value in operations.items()] + [
            mock.patch.object(image_operations.storage, "rename", lambda operation: True),
            mock.patch.object(image_operations, "_still_wanted", lambda operation: True),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.missing(control(D))

    def test_renombrado_pendiente_se_audita_una_vez(self):
        before = self.w.state()

        self.assertEqual(image_operations.finish_rename(self.operation, USER), "pending")
        self.assertEqual(self.w.state(), before)
        self.assertEqual(len(self.rows_written), 1)
        self.assertEvent(self.rows_written[0], D, control(D))

    def test_la_limpieza_audita_con_el_autor_de_la_operacion(self):
        before = self.w.state()

        self.assertEqual(image_operations.recover(self.operation), "failed")
        self.assertEqual(self.w.state(), before)
        self.assertEqual(len(self.rows_written), 1)
        self.assertEvent(self.rows_written[0], D, control(D), actor="u-autor")

    def test_la_escritura_y_los_barridos_siguientes_dejan_una_sola_fila(self):
        self.assertEqual(image_operations.finish_rename(self.operation, USER), "pending")

        for attempts in (1, 2, 7):
            later = image_operations.journal.Operation(**{**self.operation.__dict__, "intentos": attempts})
            image_operations.recover(later)

        self.assertEqual(len(self.rows_written), 1)

    def test_un_barrido_tardio_audita_si_nadie_lo_habia_hecho(self):
        later = image_operations.journal.Operation(**{**self.operation.__dict__, "intentos": 7})

        self.assertEqual(image_operations.recover(later), "failed")
        self.assertEqual(len(self.rows_written), 1)


class ThroughTheRealApplication(Audited):
    """La aplicacion ASGI real: el evento lleva el usuario autenticado y la respuesta es la de siempre."""

    def setUp(self):
        super().setUp()
        person = {**ACTOR, "usuario_id": "u-http", "roles": [{"organizacion_id": ORG, "rol": "SUPER_ADMIN"}]}

        for patcher in (
            mock.patch.object(auth_service, "resolve_current_user", lambda token: dict(person)),
            mock.patch.object(auth_service, "is_token_cached", lambda token: True),
            mock.patch("app.utils.rate_limited.check_user_rate_limit", lambda *a, **k: None),
            mock.patch.object(authorization, "catalog_scope", lambda who, org: set(self.w.catalogs)),
            mock.patch.object(catalog_service, "get_catalog_organization_id", lambda catalog_id: ORG),
            mock.patch.object(catalog_service, "get_organization", lambda organization_id: {"organizacion_id": ORG, "ruta_ftp_base": None}),
            mock.patch.object(catalog_service, "get_record", lambda catalog_id, registro_id: dict(next(r for r in self.w.rows(catalog_id) if r["registro_id"] == registro_id))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, method, path, body=None):
        headers = [("content-type", "application/json"), ("authorization", "Bearer aaa.bbb.ccc")]
        status, _, payload = asyncio.run(arequest(method, path, headers=headers, body=json.dumps(body).encode() if body is not None else b""))

        return status, json.loads(payload)

    def test_con_dash02_el_rechazo_se_audita_una_vez_y_no_se_cuenta_como_400(self):
        self.missing(control(D))

        with mock.patch.object(validation_metrics, "record") as counted:
            status, body = self.call("POST", f"/catalogs/{D}/records", {"marca": "A1", "descripcion": SECRET})

        self.assertNotEqual(status, 400)
        self.assertEqual(body["detail"]["code"], rk.REFERENCE_CONTROL_MISSING)
        self.assertEqual(len(self.rows_written), 1)
        counted.assert_not_called()

    def test_alta_edicion_y_desactivacion_por_http(self):
        self.missing(control(D))
        expected = {"detail": {"code": rk.REFERENCE_CONTROL_MISSING, "message": rk.MESSAGES[rk.REFERENCE_CONTROL_MISSING]}}
        before = self.w.state()

        for method, path, body in (
            ("POST", f"/catalogs/{D}/records", {"marca": "A1", "descripcion": SECRET}),
            ("PUT", f"/catalogs/{D}/records/d-1", {"descripcion": SECRET}),
            ("DELETE", f"/catalogs/{D}", None),
        ):
            with self.subTest(f"{method} {path}"):
                self.rows_written.clear()

                self.assertEqual(self.call(method, path, body), (409, expected))
                events = [row for row in self.rows_written if row["accion"] == "REFERENCE_CONTROL_MISSING"]
                self.assertEqual(len(events), 1)
                self.assertEvent(events[0], D, control(D), actor="u-http")

        self.assertEqual((self.w.state(), self.w.commits), (before, 0))

    def test_con_la_auditoria_caida_la_respuesta_no_cambia(self):
        self.missing(control(D))

        with mock.patch.object(audit_service, "_write", side_effect=RuntimeError("sin auditoria")):
            status, body = self.call("POST", f"/catalogs/{D}/records", {"marca": "A1"})

        self.assertEqual((status, body["detail"]["code"]), (409, rk.REFERENCE_CONTROL_MISSING))


class RejectionUsesTheRegisteredHttpHandler(unittest.TestCase):
    def test_un_rechazo_pasa_una_vez_por_el_manejador_http_de_la_app(self):
        seen = []

        async def registered(request, error):
            seen.append(error)
            return "respuesta"

        request = SimpleNamespace(scope={"app": SimpleNamespace(exception_handlers={StarletteHTTPException: registered})})
        error = rk.ReferenceKeyRejection(rk.REFERENCE_VALUE_INVALID)

        self.assertEqual(asyncio.run(rejection_audit.reference_rejection_handler(request, error)), "respuesta")
        self.assertEqual(seen, [error])


if __name__ == "__main__":
    unittest.main()
