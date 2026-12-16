"""CAT-LOOKUP etapa 2: salida del modo protegido (opcion B) y los defectos R11 (destino sin columna) y R12 (control ausente). Todo SIMULADO salvo los textos de error, copiados de BigQuery DEV."""

import unittest
from unittest import mock

from reference_stage2_world import DATASET, PROJECT, StageTwoBase, cid

from fastapi import HTTPException
from google.api_core.exceptions import BadRequest, NotFound

from app.services import reference_control as rc
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.catalog_service import catalog_service
from app.services.reference_key_service import reference_key_service as service

USER = "u-1"
ROOT = {"usuario_id": "s-1", "correo": "s@x.test", "is_super_admin": True}
ADMIN = {"usuario_id": "a-1", "correo": "a@x.test", "is_super_admin": False}
P, O, D = cid(1), cid(2), cid(3)


class UnprotectBase(StageTwoBase):
    """P: Normal PROTEGIDO, sin llave, con «conservar bajas» y columna `_activo`."""

    def setUp(self):
        super().setUp()
        self.w.catalog(1, protected=True, conserva_bajas=True, extra=[("clave", "STRING"), ("nombre", "STRING")])
        self.w.add(P, "r-a", clave="A1", nombre="Uno")
        self.control = rc.control_for(rc.SCOPE_CATALOG, P).name
        self.events = []

        for patcher in (
            mock.patch.object(rg, "_has_column", lambda catalog, name: name == "_activo" and catalog.get("conserva_bajas") is True),
            mock.patch.object(audit_service, "event", lambda actor, action, **d: self.events.append((action, d.get("outcome", Outcome.SUCCESS), d))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def state_of(self, catalog_id=P):
        return self.w.catalogs[catalog_id]["proteccion_estado"]

    def unprotect(self, actor=ROOT, catalog_id=P):
        return service.disable_protection(catalog_id, actor)

    def assertStillProtected(self, code, call):
        before = self.w.state()
        self.assertRejected(code, call)
        self.assertEqual(self.state_of(), rg.PROTECTED)

        return before


class Unprotect(UnprotectBase):
    def test_sin_llaves_referencias_ni_bajas_desprotege_bajo_los_controles_y_audita(self):
        result = self.unprotect()

        self.assertEqual((result["protegido"], result["sin_cambios"], self.state_of()), (False, False, None))
        self.assertEqual(self.w.lock_log, [rc.control_for(rc.SCOPE_ORGANIZATION, self.w.catalogs[P]["organizacion_id"]).name, self.control])
        self.assertIn(self.control, self.w.controls)
        self.assertEqual([(a, o) for a, o, _ in self.events], [(AuditAction.REFERENCE_PROTECTION_DISABLED, Outcome.SUCCESS)])

    def test_funciona_con_el_interruptor_apagado_y_en_un_historico_nacido_protegido(self):
        historic = self.w.catalog(4, historic=True, protected=True)

        self.unprotect(catalog_id=historic)

        self.assertIsNone(self.state_of(historic))

    def test_repetir_no_cambia_nada(self):
        self.unprotect()
        commits = self.w.commits

        self.assertTrue(self.unprotect()["sin_cambios"])
        self.assertEqual(self.w.commits, commits)

    def test_solo_super_admin(self):
        with self.assertRaises(HTTPException) as caught:
            self.unprotect(actor=ADMIN)

        self.assertEqual((caught.exception.status_code, self.state_of(), self.w.commits), (403, rg.PROTECTED, 0))

    def test_en_transicion_o_inactivo_no_se_desprotege(self):
        self.w.catalogs[P]["proteccion_estado"] = rg.ACTIVATING
        self.assertRejected(rk.REFERENCE_PROTECTION_PENDING, self.unprotect)
        self.w.catalogs[P].update(proteccion_estado=rg.PROTECTED, borrado_estado="PENDIENTE")
        self.assertRejected(rk.REFERENCE_KEY_CATALOG_UNSUPPORTED, self.unprotect)
        self.assertEqual(self.w.commits, 0)

    def test_sin_control_no_se_desprotege_ni_se_recrea(self):
        self.w.controls.discard(self.control)

        self.assertStillProtected(rk.REFERENCE_CONTROL_MISSING, self.unprotect)
        self.assertNotIn(self.control, self.w.controls)

    def test_un_aborto_por_concurrencia_persistente_no_desprotege(self):
        self.w.aborts = 99

        self.assertStillProtected(rk.CATALOG_BUSY, self.unprotect)

    def test_un_resultado_no_confirmado_queda_auditado_como_fallo(self):
        self.w.transaction_error = RuntimeError("respuesta perdida")

        with self.assertRaises(RuntimeError):
            self.unprotect()

        self.assertEqual([(a, o) for a, o, _ in self.events], [(AuditAction.REFERENCE_PROTECTION_DISABLED, Outcome.FAILURE)])


class Blockers(UnprotectBase):
    def blocked(self, **expected):
        error = None

        with self.assertRaises(HTTPException) as caught:
            self.unprotect()

        error = caught.exception.detail
        self.assertEqual(error["code"], rk.REFERENCE_UNPROTECT_BLOCKED)
        self.assertEqual({k: error[k] for k in expected}, expected)
        self.assertEqual((self.state_of(), self.w.commits), (rg.PROTECTED, 0))
        self.assertEqual([(a, o) for a, o, _ in self.events], [(AuditAction.REFERENCE_PROTECTION_DISABLED, Outcome.REJECTED)])

    def test_llave_declarada(self):
        self.w.fields[0]["clave_referencia"] = True
        self.blocked(llaves=1)

    def test_referencia_entrante_aunque_este_inactiva(self):
        self.w.fields[0]["clave_referencia"] = True
        destination = self.w.catalog(3, extra=[("x", "STRING")])
        self.w.reference(destination, P, "origen", active=False)
        self.w.fields[0]["clave_referencia"] = False
        self.blocked(entrantes=1, llaves=0)

    def test_referencia_saliente_aunque_este_inactiva(self):
        origin = self.w.catalog(2, key="k", extra=[("n", "STRING")])
        self.w.reference(P, origin, "destino", active=False)
        self.blocked(salientes=1)

    def test_registro_dado_de_baja(self):
        self.w.add(P, "r-b", clave="B1", _activo=False)
        self.blocked(inactivos=1)


class RacesBetweenPrecheckAndTransaction(UnprotectBase):
    """Lo que aparece DESPUES de la comprobacion previa lo rechaza la propia transaccion."""

    def after_precheck(self, change):
        real = service._assert_unprotectable

        def hooked(*args):
            real(*args)
            change()

        return mock.patch.object(service, "_assert_unprotectable", hooked)

    def test_declaracion_concurrente(self):
        with self.after_precheck(lambda: self.w.fields[0].update(clave_referencia=True)):
            self.assertStillProtected(rk.REFERENCE_UNPROTECT_BLOCKED, self.unprotect)

    def test_referencia_saliente_concurrente(self):
        origin = self.w.catalog(2, key="k", extra=[("n", "STRING")])

        with self.after_precheck(lambda: self.w.reference(P, origin, "destino")):
            self.assertStillProtected(rk.REFERENCE_UNPROTECT_BLOCKED, self.unprotect)

    def test_baja_concurrente(self):
        with self.after_precheck(lambda: self.w.add(P, "r-b", clave="B1", _activo=False)):
            self.assertStillProtected(rk.REFERENCE_UNPROTECT_BLOCKED, self.unprotect)

    def test_marca_de_eliminacion_concurrente(self):
        with self.after_precheck(lambda: self.w.catalogs[P].update(borrado_solicitado=True)):
            self.assertStillProtected(rk.REFERENCE_TARGET_INVALID, self.unprotect)


class PendingWritesAndReservations(UnprotectBase):
    def test_una_escritura_planificada_antes_no_confirma(self):
        real = rg._new_script

        def hooked(*args, **kwargs):
            script = real(*args, **kwargs)
            self.unprotect()

            return script

        with mock.patch.object(rg, "_new_script", hooked):
            self.assertRejected(rk.REFERENCE_CONFIG_CHANGED, lambda: catalog_service.create_record(P, {"clave": "B1"}, USER))

        self.assertEqual(len(self.w.rows(P)), 1)

    def test_las_reservas_se_conservan_y_siguen_vigentes(self):
        self.w.fields[0]["clave_referencia"] = False          # llave retirada
        self.w.reserve(P, "A1", "r-a")
        self.w.reserve(P, "VIEJA", "r-z")
        reservations = [dict(r) for r in self.w.reservations]

        self.unprotect()

        self.assertEqual(self.w.reservations, reservations)
        self.assertRejected(rk.REFERENCE_KEY_RESERVED, lambda: catalog_service.create_record(P, {"clave": "vieja"}, USER))
        self.assertIn(self.control, self.w.lock_log[-2:])
        self.assertEqual(len(self.w.rows(P)), 1)

    def test_negativo_sin_llave_reservada_vuelve_al_camino_sin_control(self):
        self.unprotect()

        self.assertIsNone(rg.involved_plan(catalog_service.get_catalog(P)))

    def test_con_conservacion_sigue_sin_borrado_fisico(self):
        self.unprotect()

        self.assertRejected(rk.REFERENCE_DELETE_FORBIDDEN, lambda: catalog_service.delete_record(P, "r-a"))


class DestinationWithoutColumn(StageTwoBase):
    """R11: el destino todavia no sincronizo la columna de su campo REFERENCIA."""

    def setUp(self):
        super().setUp()
        self.w.catalog(2, key="clave", extra=[("nombre", "STRING")])
        self.w.catalog(3, extra=[("x", "STRING")])
        self.w.add(O, "r-a", clave="A1", nombre="Uno")
        self.field = self.w.reference(D, O, "origen")
        self.w.unsynced.add((D, "origen"))

    def update(self, data):
        return catalog_service.update_record(O, "r-a", data, USER)

    def test_cambiar_la_llave_se_rechaza_con_codigo_propio_y_sin_nombrar_la_columna_ausente(self):
        error = self.assertRejected(rk.REFERENCE_DESTINATION_PENDING, lambda: self.update({"clave": "A2"}))

        self.assertEqual((error.status_code, self.w.rows(O)[0]["clave"]), (409, "A1"))
        self.assertNotIn("`origen`", self.client.queries[-1][0])

    def test_editar_sin_cambiar_la_llave_sigue_permitido(self):
        self.update({"clave": "A1", "nombre": "Otro"})

        self.assertEqual(self.w.rows(O)[0]["nombre"], "Otro")

    def test_otro_destino_con_columna_sigue_dando_en_uso(self):
        other = self.w.catalog(4, extra=[("y", "STRING")])
        self.w.reference(other, O, "ref")
        self.w.add(other, "o-1", ref="A1")

        self.assertRejected(rk.REFERENCE_IN_USE, lambda: self.update({"clave": "A2"}))

    def test_un_campo_desactivado_que_nunca_tuvo_columna_no_bloquea(self):
        self.field["activo"] = False

        self.update({"clave": "A2"})

        self.assertEqual(self.w.rows(O)[0]["clave"], "A2")

    def test_el_alta_en_el_origen_no_consulta_los_destinos(self):
        with mock.patch.object(rg, "_incoming_present", side_effect=AssertionError("no debe consultarse")):
            catalog_service.create_record(O, {"clave": "B1", "nombre": "Dos"}, USER)

        self.assertEqual(len(self.w.rows(O)), 2)


class DestinationColumnRead(unittest.TestCase):
    """La comprobacion real (sin el doble de las pruebas anteriores)."""

    ITEM = rg.Incoming(D, "f", f"{PROJECT}.{DATASET}.t_3", "`origen`", "STRING", {"proyecto_bigquery": PROJECT, "dataset_bigquery": DATASET, "tabla_bigquery": "t_3"}, "origen")

    def present(self, **fetch):
        with mock.patch.object(catalog_service, "_fetch_table", **fetch), mock.patch.object(catalog_service, "_physical_types", lambda table: table):
            return rg._incoming_present(self.ITEM)

    def test_columna_presente_ausente_y_tabla_ausente(self):
        self.assertTrue(self.present(return_value={"ORIGEN": "STRING"}))
        self.assertFalse(self.present(return_value={"X": "STRING"}))
        self.assertFalse(self.present(return_value=None))

    def test_un_fallo_de_lectura_impide_escribir(self):
        with self.assertRaises(rk.ReferenceKeyRejection) as caught:
            self.present(side_effect=RuntimeError("sin red"))

        self.assertEqual(caught.exception.code, rk.REFERENCE_STATE_UNAVAILABLE)


class MissingControlMessage(unittest.TestCase):
    """R12: textos medidos en BigQuery DEV."""

    CONTROL = "ref_ctl_c_5b6825b9f7354d93951e3a6eec076684"
    REAL = f"400 GET https://bigquery.googleapis.com/x: Not found: Table base-maestra-gn:catalog_manager_dev.{CONTROL} was not found in location US at [5:1]"

    def test_el_400_de_un_script_es_control_ausente(self):
        for error in (BadRequest(self.REAL), NotFound(f"Not found: Table p:d.{self.CONTROL}")):
            self.assertEqual(rk.code_from_error(error), rk.REFERENCE_CONTROL_MISSING)
            self.assertEqual(rg.rejection_from_error(error).code, rk.REFERENCE_CONTROL_MISSING)
            self.assertTrue(rc.is_missing_table(error))

    def test_negativo_otras_tablas_y_otros_errores_no_se_traducen(self):
        for text in (
            "Not found: Table p:d.catalogos was not found in location US",
            "Not found: Table p:d.ref_ctl_c_5b6825b9 was not found",
            f"Not found: Table p:d.{self.CONTROL}_copia was not found",
            f"Syntax error near {self.CONTROL}",
            "Name origen_clave not found inside d at [15:160]",
        ):
            self.assertIsNone(rk.code_from_error(BadRequest(text)), text)
            self.assertFalse(rc.is_missing_table(BadRequest(text)), text)

    def test_la_lectura_de_diagnostico_no_oculta_otros_errores(self):
        control = rc.control_for(rc.SCOPE_CATALOG, P)
        client = mock.Mock()

        with mock.patch.object(rc.bigquery_service, "client", client):
            client.query.side_effect = BadRequest(self.REAL)
            self.assertFalse(rc.exists(control))
            client.query.side_effect = BadRequest("Syntax error")

            with self.assertRaises(BadRequest):
                rc.exists(control)


if __name__ == "__main__":
    unittest.main()
