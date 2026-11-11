"""Fase 2, Paso D: `PUT /catalogs/{id}/fields/{campo_id}` y la fila de control. SOLO un cambio real de `orden` toma el control (transaccion); cualquier otro PUT sigue siendo una sentencia simple.
Sin red: BigQuery simulado con estado (fields_world.py).

    python -m unittest discover -s tests -p "test_field_put_order.py" -v
"""

import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from fields_world import CAT, CONCURRENT_UPDATE, field_row, install, routes  # noqa: E402

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import BadRequest

    from app.services import field_structure as fs
    from app.services.catalog_service import catalog_service

USER = {"usuario_id": "u-admin", "email": "admin@example.invalid", "is_super_admin": False, "roles": []}

ROWS = [
    field_row("A", "CAMPO_A", "STRING", 1),
    field_row("B", "CAMPO_B", "STRING", 2),
    field_row("C", "CAMPO_C", "INT64", 3),
    field_row("D", "CAMPO_D", "DATE", 4),
]


def put(campo_id, orden, etiqueta="Etiqueta", tipo="STRING", obligatorio=False):
    return catalog_service.update_catalog_field(CAT, campo_id, etiqueta, tipo, obligatorio, orden)


def try_put(campo_id, orden, **kw):
    try:
        return put(campo_id, orden, **kw)
    except (fs.FieldStructureRejection, HTTPException) as rejection:
        return rejection


def alta(nombre, orden):
    try:
        return catalog_service.create_catalog_field(CAT, nombre, nombre.title(), "STRING", False, orden, "u")
    except (fs.FieldStructureRejection, HTTPException) as rejection:
        return rejection


def lote(nombre, orden):
    try:
        return catalog_service.create_catalog_fields_batch(CAT, {"fields": [{"client_id": "c1", "nombre_campo": nombre, "etiqueta": nombre.title(), "tipo": "STRING", "orden": orden}]})
    except fs.FieldStructureRejection as rejection:
        return rejection


def reorden(expected, new):
    pairs = lambda o: [{"campo_id": k, "orden": v} for k, v in o.items()]  # noqa: E731

    try:
        return catalog_service.reorder_catalog_fields(CAT, {"expected": pairs(expected), "fields": pairs(new)})
    except fs.FieldStructureRejection as rejection:
        return rejection


CURRENT = {"A": 1, "B": 2, "C": 3, "D": 4}


class Base(unittest.TestCase):
    def setUp(self):
        self.client = install(self, rows=ROWS)

    def assert_structure_conflict(self, rejection):
        self.assertIsInstance(rejection, fs.FieldStructureRejection)
        self.assertEqual((rejection.code, rejection.status_code), (fs.FIELD_STRUCTURE_CONFLICT, 409))

    def row(self, campo_id):
        return next(r for r in self.client.rows if r["campo_id"] == campo_id)

    def assert_unique_orders(self):
        orders = [r["orden"] for r in self.client.active()]

        self.assertEqual(len(orders), len(set(orders)), f"ordenes duplicados: {orders}")


# --- 1) cuando toma el control y cuando NO -----------------------------------------------------------------------------------------

class WhenItTakesTheControl(Base):
    def test_un_cambio_real_de_orden_es_una_transaccion_con_control(self):
        result = put("A", 7)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.row("A")["orden"], 7)
        self.assertEqual(self.client.log, ["begin", "control", "check", "update", "commit"])
        self.assertEqual(self.client.controls[CAT], 1)
        self.assertEqual([call[0] for call in self.client.writes()], ["put"])

    def test_mismo_orden_no_toma_el_control(self):
        put("A", 1, etiqueta="Nueva etiqueta", obligatorio=True)

        self.assertEqual(self.client.log, [])
        self.assertEqual(self.client.controls[CAT], 0)
        self.assertEqual([call[0] for call in self.client.writes()], ["update"])
        self.assertEqual((self.row("A")["etiqueta"], self.row("A")["obligatorio"]), ("Nueva etiqueta", True))

    def test_un_put_sin_cambio_de_orden_ni_de_tipo_no_toma_el_control(self):
        for etiqueta, obligatorio in (("Otra", False), ("Otra", True)):
            put("B", 2, etiqueta=etiqueta, obligatorio=obligatorio)

        self.assertEqual(self.client.log, [])
        self.assertEqual(self.client.controls[CAT], 0)

    def test_cambios_mixtos_con_orden_van_juntos_en_la_misma_transaccion(self):
        put("A", 9, etiqueta="Mixta", obligatorio=True)

        self.assertEqual([call[0] for call in self.client.writes()], ["put"], "un solo script, no UPDATE + transaccion por separado")
        self.assertEqual((self.row("A")["etiqueta"], self.row("A")["obligatorio"], self.row("A")["orden"]), ("Mixta", True, 9))

    def test_el_script_lleva_control_comprobacion_y_update_con_parametros(self):
        put("A", 9)
        kind, sql, params = self.client.writes()[0]

        self.assertEqual(kind, "put")
        self.assertTrue(sql.startswith("BEGIN TRANSACTION;") and sql.endswith("COMMIT TRANSACTION;"))
        self.assertIn("c.orden = @orden AND c.campo_id != @campo_id", sql)
        self.assertIn("IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_PUT_MISSING'; END IF;", sql)
        self.assertEqual(sql.count("UPDATE `"), 2)
        self.assertEqual((params["orden"].value, params["campo_id"].value, params["catalogo_id"].value), (9, "A", CAT))
        self.assertNotIn("Etiqueta", sql, "los valores viajan como parametros")


# --- 2) concurrencia cruzada --------------------------------------------------------------------------------------------------

class Concurrency(Base):
    def test_put_vs_put_el_mismo_orden_solo_uno_gana(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", try_put("B", 7))
        put("A", 7)

        self.assert_structure_conflict(outcome["b"])
        self.assertEqual((self.row("A")["orden"], self.row("B")["orden"]), (7, 2))
        self.assert_unique_orders()

    def test_put_vs_put_con_instantanea_vieja(self):
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("a", try_put("A", 7))
        result = try_put("B", 7)

        self.assertEqual(outcome["a"]["status"], "ok")
        self.assert_structure_conflict(result)
        self.assertEqual(self.row("B")["orden"], 2)
        self.assert_unique_orders()

    def test_el_orden_ya_ocupado_se_detecta_con_el_control_y_es_un_conflicto_logico_no_de_infraestructura(self):
        # Otro campo toma el orden 7 DESPUES de la comprobacion previa y ANTES del BEGIN: la comprobacion dentro de la transaccion lo ve.
        self.client.hooks["before_begin"] = lambda client: client.committed_mutation(lambda rows: rows.append(field_row("E", "CAMPO_E", "STRING", 7)))

        with self.assertRaises(HTTPException) as caught:
            put("A", 7)

        self.assertNotIsInstance(caught.exception, fs.FieldStructureRejection)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail, "Ya existe un campo con el orden 7 en este catalogo", "el mismo mensaje que la comprobacion previa")
        self.assertEqual(self.row("A")["orden"], 1)
        self.assertEqual(self.client.controls[CAT], 0, "la version de control se revierte")

    def test_el_orden_ocupado_por_otro_campo_se_rechaza_antes_de_abrir_transaccion(self):
        with self.assertRaises(HTTPException) as caught:
            put("A", 2)

        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.client.log, [])

    def test_put_vs_reorder_el_reorden_tiene_el_control(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("p", try_put("A", 9))
        reorden(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4})

        self.assert_structure_conflict(outcome["p"])
        self.assertEqual(self.client.orders(), {"B": 1, "A": 2, "C": 3, "D": 4})
        self.assert_unique_orders()

    def test_reorder_vs_put_el_put_tiene_el_control(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("r", reorden(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))
        put("A", 9)

        self.assert_structure_conflict(outcome["r"])
        self.assertEqual(self.row("A")["orden"], 9)
        self.assert_unique_orders()

    def test_put_con_instantanea_vieja_y_reorder_confirmado(self):
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("r", reorden(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))
        result = try_put("C", 9)

        self.assert_structure_conflict(result)
        self.assertEqual(self.client.orders(), {"B": 1, "A": 2, "C": 3, "D": 4})

    def test_put_vs_batch(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", lote("NUEVO", 7))
        put("A", 7)

        self.assert_structure_conflict(outcome["b"])
        self.assertEqual([r["orden"] for r in self.client.active()].count(7), 1)
        self.assert_unique_orders()

    def test_batch_vs_put(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("p", try_put("A", 7))
        lote("NUEVO", 7)

        self.assert_structure_conflict(outcome["p"])
        self.assertEqual(self.row("A")["orden"], 1)
        self.assert_unique_orders()

    def test_put_vs_alta_individual(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("a", alta("NUEVO", 7))
        put("A", 7)

        self.assert_structure_conflict(outcome["a"])
        self.assert_unique_orders()

    def test_alta_individual_con_instantanea_vieja_y_put_confirmado(self):
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("p", try_put("A", 7))
        result = alta("NUEVO", 7)

        self.assertEqual(outcome["p"]["status"], "ok")
        self.assert_structure_conflict(result)
        self.assert_unique_orders()

    def test_snapshot_antiguo_cualquier_mutacion_confirmada_aborta_al_put(self):
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("a", alta("NUEVO", 9))
        result = try_put("A", 7)

        self.assertEqual(outcome["a"]["status"], "ok")
        self.assert_structure_conflict(result)
        self.assertEqual(self.row("A")["orden"], 1)
        self.assertEqual(put("A", 7)["status"], "ok", "reintentado con estado nuevo, funciona")


# --- 3) rollback, control ausente, auditoria --------------------------------------------------------------------------------

class SafetyNets(Base):
    def test_rollback_tras_el_control_revierte_version_orden_y_demas_atributos(self):
        self.client.fail_with = RuntimeError("fallo despues del control")
        before = self.client.snapshot()

        with self.assertRaises(RuntimeError):
            put("A", 9, etiqueta="No debe quedar", obligatorio=True)

        self.assertEqual(self.client.snapshot(), before, "ni el orden ni la etiqueta ni obligatorio")
        self.assertEqual(self.client.controls[CAT], 0)
        self.assertIsNone(self.client.control_holder)
        self.assertEqual(self.client.log[-1], "rollback")

        self.client.fail_with = None
        self.assertEqual(put("A", 9)["status"], "ok", "el control quedo libre")

    def test_error_al_tomar_el_control_es_409_y_nada_cambia(self):
        self.client.fail_at["control"] = BadRequest(CONCURRENT_UPDATE)
        before = self.client.snapshot()

        self.assert_structure_conflict(try_put("A", 9))
        self.assertEqual(self.client.snapshot(), before)

    def test_sin_fila_de_control_no_cambia_el_orden(self):
        del self.client.controls[CAT]
        before = self.client.snapshot()

        result = try_put("A", 9, etiqueta="No debe quedar")

        self.assertEqual((result.code, result.status_code), (fs.FIELD_STRUCTURE_CONTROL_MISSING, 500))
        self.assertEqual(self.client.snapshot(), before)
        self.assertNotIn(CAT, self.client.controls, "no se crea de forma perezosa")

    def test_sin_fila_de_control_un_put_sin_cambio_de_orden_sigue_funcionando(self):
        del self.client.controls[CAT]

        self.assertEqual(put("A", 1, etiqueta="Solo etiqueta")["status"], "ok")

    def test_un_campo_inexistente_sigue_siendo_404(self):
        for orden in (8, 9):          # (con un orden ya ocupado la comprobacion previa responde 409, como siempre)
            with self.subTest(orden=orden), self.assertRaises(HTTPException) as caught:
                put("NO_EXISTE", orden)

            self.assertEqual(caught.exception.status_code, 404)


class Route(Base):
    def setUp(self):
        super().setUp()
        self.audit = []

        patchers = (
            mock.patch.object(routes, "authorize_catalog", lambda *a, **k: mock.Mock(organization_id="orgA")),
            mock.patch.object(routes.audit_service, "event", lambda actor, action, **kw: self.audit.append({"accion": action.value, **kw})),
        )

        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, campo_id, orden):
        return routes.update_catalog_field(catalog_id=CAT, campo_id=campo_id, data={"etiqueta": "x", "tipo": "STRING", "orden": orden}, current_user=USER)

    def test_el_exito_se_audita_una_vez(self):
        self.call("A", 9)

        self.assertEqual([a["accion"] for a in self.audit], ["UPDATE_FIELD"])

    def test_un_conflicto_estructural_nunca_se_audita_como_exito(self):
        self.client.fail_at["control"] = BadRequest(CONCURRENT_UPDATE)

        with self.assertRaises(fs.FieldStructureRejection):
            self.call("A", 9)

        self.assertEqual(self.audit, [])

    def test_el_orden_ocupado_tampoco_se_audita_como_exito(self):
        with self.assertRaises(HTTPException):
            self.call("A", 2)

        self.assertEqual(self.audit, [])


class CalculatedField(unittest.TestCase):
    def setUp(self):
        formula = {"v": 1, "op": "AGE", "args": [{"field": "D"}], "timezone": "America/Hermosillo"}
        rows = [*ROWS[:3], field_row("D", "CAMPO_D", "DATE", 4), field_row("E", "EDAD", "INT64", 5, calculo=formula)]
        self.client = install(self, rows=rows)

    def test_un_calculado_con_cambio_de_orden_usa_el_control_y_deja_la_vista_fuera_de_la_transaccion(self):
        with mock.patch.object(catalog_service, "_auto_sync_view", mock.Mock(return_value={"action": "replaced"})) as sync:
            result = catalog_service.update_catalog_field(CAT, "E", "Edad", None, False, 9)

        self.assertEqual([call[0] for call in self.client.writes()], ["put"])
        self.assertEqual(self.client.controls[CAT], 1)
        sync.assert_called_once_with(CAT)
        self.assertEqual(result["status"], "ok")

    def test_un_calculado_sin_cambio_de_orden_no_toma_el_control(self):
        with mock.patch.object(catalog_service, "_auto_sync_view", mock.Mock(return_value={"action": "none"})):
            catalog_service.update_catalog_field(CAT, "E", "Otra etiqueta", None, False, 5)

        self.assertEqual([call[0] for call in self.client.writes()], ["update"])
        self.assertEqual(self.client.controls[CAT], 0)


if __name__ == "__main__":
    unittest.main()
