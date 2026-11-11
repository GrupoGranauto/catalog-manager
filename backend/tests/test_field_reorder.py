"""Fase 2, Paso D: reordenamiento en bloque (`PUT /catalogs/{id}/fields/order`) con control de concurrencia optimista. Sin red: BigQuery simulado con estado (fields_world.py).

El estado final se aplica como CONJUNTO (permutacion exacta 1..n) con una sola sentencia cuya guarda exige que el conjunto activo y sus ordenes sean los esperados.

    python -m unittest discover -s tests -p "test_field_reorder.py" -v
"""

import json
import os
import unittest
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from fields_world import CAT, CONCURRENT_UPDATE, OTHER_CAT, field_row, install, routes, struct_values  # noqa: E402

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException
    from google.api_core.exceptions import BadRequest, Forbidden
    from starlette.routing import Match

    from app.services import field_structure as fs
    from app.services.audit_service import AuditAction, Outcome
    from app.services.catalog_service import catalog_service
    from app.utils.authorization import Permission

USER = {"usuario_id": "u-admin", "email": "admin@example.invalid", "is_super_admin": False, "roles": []}

# Catalogo de 4 campos activos (A..D en 1..4), uno inactivo (X) y uno de otro catalogo (Z).
ROWS = [
    field_row("A", "CAMPO_A", "STRING", 1),
    field_row("B", "CAMPO_B", "STRING", 2),
    field_row("C", "CAMPO_C", "INT64", 3),
    field_row("D", "CAMPO_D", "DATE", 4),
    field_row("X", "CAMPO_X", "STRING", 5, activo=False),
    field_row("Z", "CAMPO_Z", "STRING", 1, catalogo_id=OTHER_CAT),
]


def pairs(**orders):
    return [{"campo_id": campo_id, "orden": orden} for campo_id, orden in orders.items()]


def body(expected, new):
    return {"expected": pairs(**expected), "fields": pairs(**new)}


CURRENT = {"A": 1, "B": 2, "C": 3, "D": 4}


class Base(unittest.TestCase):
    def setUp(self):
        self.client = install(self, rows=ROWS)

    def reorder(self, data):
        return catalog_service.reorder_catalog_fields(CAT, data)

    def rejected(self, data):
        before = self.client.snapshot()

        with self.assertRaises(fs.FieldStructureRejection) as caught:
            self.reorder(data)

        return caught.exception, before


# --- 1) reordenamientos validos ------------------------------------------------------------------------------------------------

class ValidReorders(Base):
    def test_reorden_valido(self):
        result = self.reorder(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        self.assertEqual(self.client.orders(), {"B": 1, "A": 2, "C": 3, "D": 4})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["count"], 4)
        self.assertEqual(result["moved"], 2)
        self.assertEqual(result["fields"], [{"campo_id": "B", "orden": 1}, {"campo_id": "A", "orden": 2}, {"campo_id": "C", "orden": 3}, {"campo_id": "D", "orden": 4}])
        self.assertEqual(result["view"], {"status": "not_required"})

    def test_intercambio_de_dos_en_una_sola_sentencia_sin_estado_intermedio(self):
        self.reorder(body({"A": 1, "B": 2, "C": 3, "D": 4}, {"A": 2, "B": 1, "C": 3, "D": 4}))

        self.assertEqual([call[0] for call in self.client.writes()], ["reorder"], "no son dos PUT: es UN conjunto, en una sola transaccion")
        self.assertEqual(self.client.orders(), {"A": 2, "B": 1, "C": 3, "D": 4})

    def test_reorden_completo_de_varios(self):
        self.reorder(body(CURRENT, {"D": 1, "C": 2, "B": 3, "A": 4}))

        self.assertEqual(self.client.orders(), {"D": 1, "C": 2, "B": 3, "A": 4})
        self.assertEqual(sorted(self.client.orders().values()), [1, 2, 3, 4], "permutacion exacta, sin huecos ni repetidos")

    def test_el_estado_esperado_puede_tener_huecos_el_nuevo_los_elimina(self):
        client = install(self, rows=[field_row("A", "A", "STRING", 2), field_row("B", "B", "STRING", 5), field_row("C", "C", "STRING", 9)])

        catalog_service.reorder_catalog_fields(CAT, body({"A": 2, "B": 5, "C": 9}, {"C": 1, "A": 2, "B": 3}))

        self.assertEqual(client.orders(), {"C": 1, "A": 2, "B": 3})

    def test_un_catalogo_con_un_solo_campo(self):
        client = install(self, rows=[field_row("A", "A", "STRING", 4)])

        result = catalog_service.reorder_catalog_fields(CAT, body({"A": 4}, {"A": 1}))

        self.assertEqual(client.orders(), {"A": 1})
        self.assertEqual(result["moved"], 1)

    def test_el_mismo_orden_es_idempotente_y_no_escribe(self):
        result = self.reorder(body(CURRENT, CURRENT))

        self.assertEqual(result["moved"], 0)
        self.assertEqual(self.client.writes(), [])
        self.assertEqual(self.client.orders(), CURRENT)

    def test_los_campos_inactivos_y_ajenos_no_se_tocan(self):
        before = {r["campo_id"]: r["orden"] for r in self.client.rows if r["campo_id"] in ("X", "Z")}

        self.reorder(body(CURRENT, {"D": 1, "C": 2, "B": 3, "A": 4}))

        self.assertEqual({r["campo_id"]: r["orden"] for r in self.client.rows if r["campo_id"] in ("X", "Z")}, before)


# --- 2) validacion de la peticion -------------------------------------------------------------------------------------------

class Validation(Base):
    def assert_invalid(self, data, code=fs.FIELD_ORDER_INVALID):
        rejection, before = self.rejected(data)

        self.assertEqual(rejection.code, code)
        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.writes(), [])

        return rejection

    def test_campo_id_duplicado(self):
        self.assert_invalid({"expected": pairs(A=1, B=2, C=3, D=4), "fields": [{"campo_id": "A", "orden": 1}, {"campo_id": "A", "orden": 2}, {"campo_id": "C", "orden": 3}, {"campo_id": "D", "orden": 4}]})
        self.assert_invalid({"expected": [{"campo_id": "A", "orden": 1}, {"campo_id": "A", "orden": 2}], "fields": pairs(A=1, B=2)})

    def test_orden_duplicado(self):
        self.assert_invalid(body(CURRENT, {"A": 1, "B": 1, "C": 2, "D": 3}))
        self.assert_invalid(body({"A": 1, "B": 1, "C": 3, "D": 4}, {"A": 1, "B": 2, "C": 3, "D": 4}))

    def test_hueco_o_no_permutacion_exacta(self):
        for new in ({"A": 1, "B": 2, "C": 4, "D": 5}, {"A": 2, "B": 3, "C": 4, "D": 5}, {"A": 1, "B": 2, "C": 3, "D": 5}, {"A": 0, "B": 1, "C": 2, "D": 3}):
            with self.subTest(orden=new):
                self.assert_invalid(body(CURRENT, new))

    def test_orden_que_no_es_entero_positivo(self):
        for bad in (0, -1, True, 1.0, "1", None):
            with self.subTest(orden=bad):
                self.assert_invalid({"expected": pairs(A=1, B=2, C=3, D=4), "fields": [{"campo_id": "A", "orden": bad}, *pairs(B=2, C=3, D=4)]})

    def test_expected_y_fields_deben_tener_los_mismos_campos(self):
        self.assert_invalid({"expected": pairs(A=1, B=2, C=3), "fields": pairs(A=1, B=2, C=3, D=4)})

    def test_forma_del_cuerpo(self):
        for data in (None, [], "x", {}, {"fields": []}, {"expected": []}, {"expected": [], "fields": []}, {"expected": "x", "fields": "y"},
                     {"expected": pairs(A=1), "fields": pairs(A=1), "extra": 1}, {"expected": [{"campo_id": "A"}], "fields": [{"campo_id": "A", "orden": 1}]},
                     {"expected": [{"campo_id": "A", "orden": 1, "x": 1}], "fields": pairs(A=1)}, {"expected": [{"campo_id": 5, "orden": 1}], "fields": pairs(A=1)}):
            with self.subTest(body=data):
                self.assert_invalid(data)

    def test_falta_un_campo_activo_es_un_conflicto_de_estructura(self):
        # El cliente no conocia D (alguien lo agrego): su vista esta desactualizada.
        rejection, before = self.rejected(body({"A": 1, "B": 2, "C": 3}, {"C": 1, "B": 2, "A": 3}))

        self.assertEqual((rejection.code, rejection.status_code), (fs.FIELD_ORDER_CONFLICT, 409))
        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.writes(), [])

    def test_campo_de_otro_catalogo(self):
        rejection, before = self.rejected(body({**CURRENT, "Z": 5}, {"A": 1, "B": 2, "C": 3, "D": 4, "Z": 5}))

        self.assertEqual((rejection.code, rejection.status_code), (fs.FIELD_CATALOG_MISMATCH, 400))
        self.assertEqual(rejection.issues[0].campo_id, "Z")
        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.writes(), [])

    def test_campo_inactivo_o_inexistente(self):
        inactive, before = self.rejected(body({**CURRENT, "X": 5}, {"A": 1, "B": 2, "C": 3, "D": 4, "X": 5}))

        self.assertEqual((inactive.code, inactive.status_code), (fs.FIELD_NOT_FOUND, 404))

        missing, _ = self.rejected(body({**CURRENT, "no-existe": 5}, {"A": 1, "B": 2, "C": 3, "D": 4, "no-existe": 5}))

        self.assertEqual((missing.code, missing.status_code), (fs.FIELD_NOT_FOUND, 404))
        self.assertEqual(self.client.snapshot(), before)

    def test_todos_los_desconocidos_se_reportan(self):
        rejection, _ = self.rejected(body({**CURRENT, "X": 5, "Z": 6}, {"A": 1, "B": 2, "C": 3, "D": 4, "X": 5, "Z": 6}))

        self.assertEqual(sorted((i.campo_id, i.code) for i in rejection.issues), [("X", fs.FIELD_NOT_FOUND), ("Z", fs.FIELD_CATALOG_MISMATCH)])

    def test_el_error_es_estable(self):
        rejection, _ = self.rejected(body(CURRENT, {"A": 1, "B": 1, "C": 3, "D": 4}))

        self.assertEqual(set(rejection.detail) - {"errors"}, {"code", "message", "field"})
        self.assertEqual(rejection.detail["code"], "FIELD_ORDER_INVALID")

        for forbidden in ("SELECT", "UPDATE", "catalogos_campos"):
            self.assertNotIn(forbidden, json.dumps(rejection.detail))


# --- 3) concurrencia optimista y carreras -----------------------------------------------------------------------------------

class Concurrency(Base):
    def conflict(self, data):
        rejection, before = self.rejected(data)

        self.assertEqual((rejection.code, rejection.status_code), (fs.FIELD_ORDER_CONFLICT, 409))
        self.assertEqual(rejection.detail["message"], fs.MSG_ORDER_CONFLICT)

        return before

    def test_el_estado_esperado_esta_desactualizado_y_no_se_envia_nada(self):
        # El cliente vio A=2, B=1, pero otra persona ya cambio el orden: ahora A=1, B=2.
        before = self.conflict(body({"A": 2, "B": 1, "C": 3, "D": 4}, {"A": 1, "B": 2, "C": 4, "D": 3}))

        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.writes(), [], "la comprobacion previa corta: ni siquiera se envia el UPDATE")

    def test_carrera_otra_persona_reordena_entre_la_lectura_y_la_escritura(self):
        def concurrent_reorder(client):
            for row in client.rows:
                if row["campo_id"] in ("A", "B"):
                    row["orden"] = 3 - row["orden"]            # A=2, B=1

        self.client.before_dml = concurrent_reorder

        self.conflict(body(CURRENT, {"D": 1, "C": 2, "B": 3, "A": 4}))

        self.assertEqual(self.client.orders(), {"A": 2, "B": 1, "C": 3, "D": 4}, "queda lo que hizo la otra persona: NO se sobrescribe")
        self.assertEqual(len(self.client.writes()), 1, "la sentencia se envio y su guarda no actualizo ninguna fila")

    def test_carrera_se_agrega_un_campo(self):
        self.client.before_dml = lambda client: client.rows.append(field_row("N", "NUEVO", "STRING", 5))
        before = self.client.snapshot()

        self.conflict(body(CURRENT, {"D": 1, "C": 2, "B": 3, "A": 4}))

        self.assertEqual(self.client.snapshot(), before + [field_row("N", "NUEVO", "STRING", 5)])
        self.assertEqual(self.client.orders(), {**CURRENT, "N": 5})

    def test_carrera_se_desactiva_un_campo(self):
        def deactivate(client):
            next(r for r in client.rows if r["campo_id"] == "C")["activo"] = False

        self.client.before_dml = deactivate

        self.conflict(body(CURRENT, {"D": 1, "C": 2, "B": 3, "A": 4}))

        self.assertEqual(self.client.orders(), {"A": 1, "B": 2, "D": 4})

    def test_cero_estado_parcial_en_cualquier_conflicto(self):
        # Aunque la guarda falle por un solo campo, ningun otro cambia.
        def concurrent(client):
            next(r for r in client.rows if r["campo_id"] == "D")["orden"] = 9

        self.client.before_dml = concurrent

        self.conflict(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        self.assertEqual(self.client.orders(), {"A": 1, "B": 2, "C": 3, "D": 9}, "A y B no se movieron aunque eran validos")

    def test_filas_afectadas_inesperadas(self):
        for affected in (0, 1, 3):
            with self.subTest(afectadas=affected):
                client = install(self, rows=ROWS)
                client.affected_override = affected

                before = client.snapshot()

                with self.assertRaises(fs.FieldStructureRejection) as caught:
                    catalog_service.reorder_catalog_fields(CAT, body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

                self.assertEqual(caught.exception.code, fs.FIELD_ORDER_CONFLICT)
                self.assertEqual(client.snapshot(), before, "cifra inesperada: se revierte todo")
                self.assertEqual(client.controls[CAT], 0, "tambien la version de control")

    def test_un_fallo_de_bigquery_no_cambia_nada_y_se_propaga(self):
        self.client.fail_with = RuntimeError("boom con detalles internos")
        before = self.client.snapshot()

        with self.assertRaises(RuntimeError):
            self.reorder(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        self.assertEqual(self.client.snapshot(), before)

    def test_dos_reordenamientos_con_el_mismo_estado_esperado_solo_aplica_el_primero(self):
        self.reorder(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        # El segundo cliente cargo la pantalla ANTES del primero: su `expected` ya no es el actual.
        self.conflict(body(CURRENT, {"D": 1, "C": 2, "B": 3, "A": 4}))

        self.assertEqual(self.client.orders(), {"B": 1, "A": 2, "C": 3, "D": 4})


# --- 3b) el reorden comparte la fila de control con las altas ----------------------------------------------------------------

# Catalogo con HUECOS (D en 6): los ordenes 4 y 5 estan libres para una alta, y un reorden (permutacion 1..4) los ocupa.
GAP = {"A": 1, "B": 2, "C": 3, "D": 6}
GAP_ROWS = [*ROWS[:3], field_row("D", "CAMPO_D", "DATE", 6), *ROWS[4:]]


def alta(nombre, orden):
    """Alta individual (via servicio) que devuelve su resultado o el rechazo."""

    try:
        return catalog_service.create_catalog_field(CAT, nombre, nombre.title(), "STRING", False, orden, "u")
    except fs.FieldStructureRejection as rejection:
        return rejection


def lote(nombre, orden):
    try:
        return catalog_service.create_catalog_fields_batch(CAT, {"fields": [{"client_id": "c1", "nombre_campo": nombre, "etiqueta": nombre.title(), "tipo": "STRING", "orden": orden}]})
    except fs.FieldStructureRejection as rejection:
        return rejection


def reorden(new, expected=None):
    try:
        return catalog_service.reorder_catalog_fields(CAT, body(expected or CURRENT, new))
    except fs.FieldStructureRejection as rejection:
        return rejection


class ReorderControl(Base):
    FLIP = {"B": 1, "A": 2, "C": 3, "D": 4}
    REVERSED = {"D": 1, "C": 2, "B": 3, "A": 4}

    def assert_structure_conflict(self, rejection):
        self.assertIsInstance(rejection, fs.FieldStructureRejection)
        self.assertEqual((rejection.code, rejection.status_code), (fs.FIELD_STRUCTURE_CONFLICT, 409))

    def assert_no_duplicate_orders(self):
        orders = [r["orden"] for r in self.client.active()]

        self.assertEqual(len(orders), len(set(orders)), f"ordenes duplicados: {orders}")

    def test_el_reorden_sigue_el_orden_control_update_commit(self):
        self.reorder(body(CURRENT, self.FLIP))

        self.assertEqual(self.client.log, ["begin", "control", "reorder", "commit"])
        self.assertEqual(self.client.controls[CAT], 1)
        self.assertIsNone(self.client.control_holder)

    def test_un_reorden_sin_cambios_no_abre_transaccion_ni_toca_el_control(self):
        self.reorder(body(CURRENT, CURRENT))

        self.assertEqual(self.client.log, [])
        self.assertEqual(self.client.controls[CAT], 0)

    # -- el defecto medido en DEV: reorden vs alta --
    def test_alta_con_instantanea_vieja_y_reorden_confirmado_entre_medias_aborta_la_alta(self):
        # DEV: un UPDATE de orden confirmado entre el BEGIN y el control del alta no la abortaba. Con HUECOS (D en 6) el orden 4 esta libre en la comprobacion previa y el reorden
        # (permutacion 1..4) lo ocupa: sin control quedaban dos campos activos con orden 4.
        client = install(self, rows=GAP_ROWS)
        outcome = {}

        client.hooks["before_control"] = lambda c: outcome.setdefault("r", reorden({"A": 1, "B": 2, "C": 3, "D": 4}, expected=GAP))
        result = alta("NUEVO", 4)

        self.assertEqual(outcome["r"]["moved"], 1, "el reorden confirmo")
        self.assert_structure_conflict(result)
        self.assertEqual(client.orders(), {"A": 1, "B": 2, "C": 3, "D": 4})
        self.assertNotIn("NUEVO", {r["nombre_campo"] for r in client.active()})
        orders = [r["orden"] for r in client.active()]
        self.assertEqual(len(orders), len(set(orders)))

    def test_reorden_con_instantanea_vieja_y_alta_confirmada_entre_medias_aborta_el_reorden(self):
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("a", alta("NUEVO", 5))
        result = reorden(self.REVERSED)

        self.assertEqual(outcome["a"]["status"], "ok", "el alta confirmo")
        self.assert_structure_conflict(result)
        self.assertEqual({r["campo_id"]: r["orden"] for r in self.client.active() if r["campo_id"] in CURRENT}, CURRENT, "el reorden no escribio nada")
        self.assert_no_duplicate_orders()

    def test_alta_individual_mientras_el_reorden_tiene_el_control(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("a", alta("NUEVO", 5))
        self.reorder(body(CURRENT, self.FLIP))

        self.assert_structure_conflict(outcome["a"])
        self.assertEqual(self.client.orders(), self.FLIP)
        self.assert_no_duplicate_orders()

    def test_reorden_mientras_una_alta_individual_tiene_el_control(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("r", reorden(self.FLIP))
        alta("NUEVO", 5)

        self.assert_structure_conflict(outcome["r"])
        self.assertEqual({r["orden"] for r in self.client.active()}, {1, 2, 3, 4, 5})
        self.assert_no_duplicate_orders()

    def test_batch_primero_y_reorden_despues_con_el_expected_nuevo(self):
        self.assertEqual(lote("NUEVO", 5)["count"], 1)

        # El cliente vio 4 campos: su `expected` quedo desactualizado -> 409 de orden; con el estado nuevo funciona.
        stale = reorden(self.REVERSED)

        self.assertEqual((stale.code, stale.status_code), (fs.FIELD_ORDER_CONFLICT, 409))

        new_id = next(r["campo_id"] for r in self.client.active() if r["nombre_campo"] == "NUEVO")
        done = catalog_service.reorder_catalog_fields(CAT, body({**CURRENT, new_id: 5}, {"D": 1, "C": 2, "B": 3, "A": 4, new_id: 5}))

        self.assertEqual(done["moved"], 4)
        self.assert_no_duplicate_orders()

    def test_reorden_primero_y_batch_despues(self):
        self.reorder(body(CURRENT, self.FLIP))

        result = lote("NUEVO", 2)

        self.assertIsInstance(result, fs.FieldStructureRejection, "el orden 2 ya lo tiene A tras el reorden: conflicto detectado por la comprobacion dentro de la transaccion")
        self.assertEqual(lote("NUEVO", 5)["count"], 1)
        self.assert_no_duplicate_orders()

    def test_batch_y_reorden_simultaneos_solo_uno_confirma(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("r", reorden(self.FLIP))
        result = lote("NUEVO", 5)

        self.assertEqual(result["count"], 1)
        self.assert_structure_conflict(outcome["r"])
        self.assertEqual(self.client.orders()["A"], 1, "el reorden perdedor no escribio nada")
        self.assert_no_duplicate_orders()

    def test_batch_con_instantanea_vieja_y_reorden_confirmado(self):
        client = install(self, rows=GAP_ROWS)
        outcome = {}

        client.hooks["before_control"] = lambda c: outcome.setdefault("r", reorden({"A": 1, "B": 2, "C": 3, "D": 4}, expected=GAP))
        result = lote("NUEVO", 4)

        self.assert_structure_conflict(result)
        self.assertEqual(client.orders(), {"A": 1, "B": 2, "C": 3, "D": 4})

    # -- reorden vs reorden --
    def test_dos_reordenes_distintos_a_la_vez_un_solo_estado_final_integro(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", reorden(self.REVERSED))
        self.reorder(body(CURRENT, self.FLIP))

        self.assert_structure_conflict(outcome["b"])
        self.assertEqual(self.client.orders(), self.FLIP, "el estado final es ENTERAMENTE el del primero, sin mezcla parcial")

    def test_dos_reordenes_identicos_a_la_vez_el_segundo_es_conflicto_determinista(self):
        outcome = {}

        self.client.hooks["after_control"] = lambda client: outcome.setdefault("b", reorden(self.FLIP))
        self.reorder(body(CURRENT, self.FLIP))

        self.assert_structure_conflict(outcome["b"])
        self.assertEqual(self.client.orders(), self.FLIP)
        self.assertEqual(self.client.controls[CAT], 1, "solo uno modifico el control")

    def test_dos_reordenes_identicos_en_secuencia_el_segundo_es_conflicto_de_orden(self):
        self.reorder(body(CURRENT, self.FLIP))

        second = reorden(self.FLIP)                      # su `expected` ya no es el actual

        self.assertEqual((second.code, second.status_code), (fs.FIELD_ORDER_CONFLICT, 409))

    def test_reorden_con_instantanea_vieja_y_otro_reorden_confirmado(self):
        outcome = {}

        self.client.hooks["before_control"] = lambda client: outcome.setdefault("a", reorden(self.FLIP))
        result = reorden(self.REVERSED)

        self.assert_structure_conflict(result)
        self.assertEqual(self.client.orders(), self.FLIP)

    # -- control faltante, rollback, expected --
    def test_sin_fila_de_control_el_reorden_no_modifica_nada(self):
        del self.client.controls[CAT]
        before = self.client.snapshot()

        result = reorden(self.FLIP)

        self.assertEqual((result.code, result.status_code), (fs.FIELD_STRUCTURE_CONTROL_MISSING, 500))
        self.assertEqual(self.client.snapshot(), before)
        self.assertNotIn(CAT, self.client.controls, "no se crea de forma perezosa")

    def test_rollback_tras_el_control_revierte_la_version_y_los_ordenes(self):
        self.client.fail_with = RuntimeError("fallo despues del control")
        before = self.client.snapshot()

        with self.assertRaises(RuntimeError):
            self.reorder(body(CURRENT, self.FLIP))

        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.client.controls[CAT], 0)
        self.assertIsNone(self.client.control_holder)
        self.assertEqual(self.client.log[-1], "rollback")

        self.client.fail_with = None
        self.assertEqual(self.reorder(body(CURRENT, self.FLIP))["moved"], 2, "el control quedo libre")

    def test_expected_desactualizado_dentro_de_la_transaccion_revierte_tambien_el_control(self):
        self.client.before_dml = lambda client: [row.__setitem__("orden", 3 - row["orden"]) for row in client.rows if row["campo_id"] in ("A", "B")]

        result = reorden(self.REVERSED)

        self.assertEqual((result.code, result.status_code), (fs.FIELD_ORDER_CONFLICT, 409))
        self.assertEqual(self.client.controls[CAT], 0, "la version de control no avanza si no se reordeno nada")
        self.assertEqual(self.client.orders(), {"A": 2, "B": 1, "C": 3, "D": 4})

    def test_fallos_al_tomar_el_control_son_409_y_no_se_disfrazan_los_demas(self):
        self.client.fail_at["control"] = BadRequest(CONCURRENT_UPDATE)

        self.assert_structure_conflict(reorden(self.FLIP))

        for error in (Forbidden("permiso insuficiente"), RuntimeError("boom")):
            client = install(self, rows=ROWS)
            client.fail_at["control"] = error

            with self.assertRaises(type(error)):
                catalog_service.reorder_catalog_fields(CAT, body(CURRENT, self.FLIP))


# --- 4) vista __calc -----------------------------------------------------------------------------------------------------------

class CalculatedView(unittest.TestCase):
    def setUp(self):
        formula = {"v": 1, "op": "AGE", "args": [{"field": "D"}], "timezone": "America/Hermosillo"}
        rows = [*ROWS[:3], field_row("D", "CAMPO_D", "DATE", 4), field_row("E", "EDAD", "INT64", 5, calculo=formula)]

        self.client = install(self, rows=rows)
        self.current = {"A": 1, "B": 2, "C": 3, "D": 4, "E": 5}
        self.new = {"E": 1, "D": 2, "C": 3, "B": 4, "A": 5}

    def test_con_calculados_la_vista_se_regenera_una_vez(self):
        with mock.patch.object(catalog_service, "_auto_sync_view", mock.Mock(return_value={"action": "replaced"})) as sync:
            result = catalog_service.reorder_catalog_fields(CAT, body(self.current, self.new))

        sync.assert_called_once_with(CAT)
        self.assertEqual(result["view"], {"status": "ready"})

    def test_si_falla_la_vista_el_orden_se_conserva_y_se_informa_pendiente(self):
        with mock.patch.object(catalog_service, "_fetch_table", lambda ref: object()), \
             mock.patch.object(catalog_service, "sync_calculated_view", mock.Mock(side_effect=RuntimeError("DDL fallo"))):
            with self.assertLogs(level="ERROR"):
                result = catalog_service.reorder_catalog_fields(CAT, body(self.current, self.new))

        self.assertEqual(self.client.orders(), self.new, "la metadata no se revierte")
        self.assertEqual(result["view"], {"status": "pending", "reason": "sync_failed"})

    def test_sin_tabla_fisica_queda_pendiente(self):
        self.assertEqual(catalog_service.reorder_catalog_fields(CAT, body(self.current, self.new))["view"], {"status": "pending", "reason": "table_missing"})

    def test_un_reorden_sin_cambios_no_toca_la_vista(self):
        with mock.patch.object(catalog_service, "_auto_sync_view", mock.Mock()) as sync:
            catalog_service.reorder_catalog_fields(CAT, body(self.current, self.current))

        sync.assert_not_called()


# --- 5) SQL: estructura y parametros -------------------------------------------------------------------------------------------

class SqlShape(Base):
    def test_un_update_con_from_unnest_y_las_dos_guardas(self):
        self.reorder(body(CURRENT, {"D": 1, "C": 2, "B": 3, "A": 4}))
        kind, sql, params = self.client.writes()[0]

        self.assertEqual(kind, "reorder")
        self.assertEqual(sql.count("UPDATE `"), 2, "el UPDATE de control y el UPDATE del reorden")
        self.assertIn("catalog_field_structure_control", sql)
        self.assertIn("IF @@row_count != 1 THEN RAISE USING MESSAGE = 'FIELD_CONTROL_MISSING'; END IF;", sql)
        self.assertIn("IF @@row_count != @moved THEN RAISE USING MESSAGE = 'FIELD_ORDER_CONFLICT'; END IF;", sql)
        self.assertTrue(sql.startswith("BEGIN TRANSACTION;") and sql.endswith("COMMIT TRANSACTION;"))
        self.assertGreater(sql.index("FROM UNNEST(@pairs)"), sql.index("FIELD_CONTROL_MISSING"), "el control va ANTES del UPDATE con guardas")
        self.assertIn("SET orden = m.orden_nuevo", sql)
        self.assertIn("FROM UNNEST(@pairs) AS m", sql)
        self.assertIn("t.campo_id = m.campo_id", sql)
        self.assertIn("t.activo = TRUE", sql)
        self.assertIn("t.orden <> m.orden_nuevo", sql)
        # Guarda 1: el conjunto activo tiene exactamente `total` campos. Guarda 2: todos conservan el orden esperado.
        self.assertIn("a.activo = TRUE ) = @total", sql)
        self.assertIn("JOIN UNNEST(@pairs) AS p ON p.campo_id = a.campo_id", sql)
        self.assertIn("a.orden = p.orden_esperado ) = @total", sql)
        self.assertEqual(sql.count("= @total"), 2)

        for value in ("CAMPO_A", "'A'", "orden = 1"):
            self.assertNotIn(value, sql, "los valores viajan como parametros")

    def test_parametros_tipados(self):
        self.reorder(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))
        _, _, params = self.client.writes()[0]

        self.assertEqual(params["pairs"].array_type, "STRUCT")
        self.assertEqual(
            sorted(struct_values(params["pairs"]), key=lambda p: p["campo_id"]),
            [{"campo_id": "A", "orden_esperado": 1, "orden_nuevo": 2}, {"campo_id": "B", "orden_esperado": 2, "orden_nuevo": 1},
             {"campo_id": "C", "orden_esperado": 3, "orden_nuevo": 3}, {"campo_id": "D", "orden_esperado": 4, "orden_nuevo": 4}],
        )
        self.assertEqual((params["total"].type_, params["total"].value), ("INT64", 4))
        self.assertEqual((params["moved"].type_, params["moved"].value), ("INT64", 2))
        self.assertEqual(params["catalogo_id"].value, CAT)

    def test_no_hay_swaps_ni_valores_temporales(self):
        self.reorder(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        self.assertEqual(len(self.client.writes()), 1)

        for order in self.client.orders().values():
            self.assertIn(order, (1, 2, 3, 4))


# --- 6) ruta: estado, auditoria y permisos -------------------------------------------------------------------------------------

class Route(unittest.TestCase):
    def setUp(self):
        self.client = install(self, rows=ROWS)
        self.audit = []
        self.authorized = []

        def authorize(user, catalog_id, permission, **kw):
            self.authorized.append((catalog_id, permission))

            return mock.Mock(organization_id="orgA")

        for patcher in (
            mock.patch.object(routes, "authorize_catalog", authorize),
            mock.patch.object(routes.audit_service, "event", lambda actor, action, **kw: self.audit.append({"accion": action.value, "actor": actor, **kw})),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, data):
        return routes.reorder_catalog_fields(catalog_id=CAT, data=data, current_user=USER)

    def test_el_exito_es_200(self):
        route = next(r for r in routes.router.routes if r.path == "/catalogs/{catalog_id}/fields/order" and "PUT" in r.methods)

        self.assertIn(route.status_code, (None, 200))

    def test_order_se_resuelve_a_la_ruta_de_reorden_y_no_a_la_de_un_campo(self):
        scope = {"type": "http", "method": "PUT", "path": f"/catalogs/{CAT}/fields/order", "root_path": "", "query_string": b"", "headers": []}
        first = next(r for r in routes.router.routes if r.matches(scope)[0] == Match.FULL)

        self.assertIs(first.endpoint, routes.reorder_catalog_fields)

        other = {**scope, "path": f"/catalogs/{CAT}/fields/un-campo-id"}
        generic = next(r for r in routes.router.routes if r.matches(other)[0] == Match.FULL)

        self.assertIs(generic.endpoint, routes.update_catalog_field)

    def test_la_respuesta_no_incluye_datos_solo_de_auditoria(self):
        result = self.call(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        self.assertNotIn("audit", result)
        self.assertEqual(set(result), {"status", "count", "moved", "fields", "view"})

    def test_requiere_manage_fields_sobre_el_catalogo_real(self):
        self.call(body(CURRENT, CURRENT))

        self.assertEqual(self.authorized, [(CAT, Permission.MANAGE_FIELDS)])

    def test_sin_permiso_no_se_valida_ni_se_escribe_ni_se_audita(self):
        def deny(user, catalog_id, permission, **kw):
            raise HTTPException(status_code=403, detail="sin permiso")

        before = self.client.snapshot()

        with mock.patch.object(routes, "authorize_catalog", deny), mock.patch.object(catalog_service, "reorder_catalog_fields", mock.Mock()) as service:
            with self.assertRaises(HTTPException) as caught:
                self.call(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        self.assertEqual(caught.exception.status_code, 403)
        service.assert_not_called()
        self.assertEqual(self.client.snapshot(), before)
        self.assertEqual(self.audit, [])

    def test_auditoria_de_un_reordenamiento(self):
        self.call(body(CURRENT, {"D": 1, "A": 2, "B": 3, "C": 4}))

        self.assertEqual([a["accion"] for a in self.audit], [AuditAction.REORDER_CATALOG_FIELDS.value])

        event = self.audit[0]

        self.assertEqual(event["actor"]["usuario_id"], "u-admin")
        self.assertEqual((event["organization_id"], event["catalog_id"]), ("orgA", CAT))
        self.assertNotIn("outcome", event)

        metadata = event["metadata"]

        self.assertEqual((metadata["count"], metadata["moved"]), (4, 4))
        self.assertEqual(metadata["moved_field_ids"], ["A", "B", "C", "D"])
        self.assertEqual(metadata["from_positions"], [1, 2, 3, 4])
        self.assertEqual(metadata["to_positions"], [2, 3, 4, 1])
        self.assertFalse(metadata["moved_truncated"])
        self.assertEqual(metadata["view_status"], "not_required")

    def test_solo_los_campos_que_se_mueven_van_a_la_auditoria(self):
        self.call(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        metadata = self.audit[0]["metadata"]

        self.assertEqual(metadata["moved_field_ids"], ["A", "B"])
        self.assertEqual((metadata["from_positions"], metadata["to_positions"]), ([1, 2], [2, 1]))

    def test_un_rechazo_se_audita_como_rejected_sin_evento_de_exito(self):
        with self.assertRaises(fs.FieldStructureRejection):
            self.call(body(CURRENT, {"A": 1, "B": 1, "C": 3, "D": 4}))

        self.assertEqual(len(self.audit), 1)

        event = self.audit[0]

        self.assertEqual(event["accion"], "REORDER_CATALOG_FIELDS")
        self.assertEqual((event["outcome"], event["status_code"]), (Outcome.REJECTED, 400))
        self.assertEqual(event["metadata"]["reason"], fs.FIELD_ORDER_INVALID)
        self.assertNotIn("moved", event["metadata"])

    def test_un_conflicto_de_concurrencia_se_audita_como_rechazo_409(self):
        with self.assertRaises(fs.FieldStructureRejection):
            self.call(body({"A": 2, "B": 1, "C": 3, "D": 4}, {"A": 1, "B": 2, "C": 3, "D": 4}))

        self.assertEqual((self.audit[0]["outcome"], self.audit[0]["status_code"]), (Outcome.REJECTED, 409))
        self.assertEqual(self.audit[0]["metadata"]["reason"], fs.FIELD_ORDER_CONFLICT)

    def test_un_conflicto_estructural_se_audita_como_rechazo_y_nunca_como_exito(self):
        self.client.fail_at["control"] = BadRequest(CONCURRENT_UPDATE)

        with self.assertRaises(fs.FieldStructureRejection):
            self.call(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        self.assertEqual(len(self.audit), 1)
        self.assertEqual((self.audit[0]["outcome"], self.audit[0]["status_code"]), (Outcome.REJECTED, 409))
        self.assertEqual(self.audit[0]["metadata"]["reason"], fs.FIELD_STRUCTURE_CONFLICT)
        self.assertNotIn("moved", self.audit[0]["metadata"])

    def test_un_fallo_inesperado_se_audita_como_failure_sin_el_mensaje(self):
        self.client.fail_with = RuntimeError("detalle interno secreto")

        with self.assertRaises(RuntimeError):
            self.call(body(CURRENT, {"B": 1, "A": 2, "C": 3, "D": 4}))

        event = self.audit[0]

        self.assertEqual((event["outcome"], event["status_code"]), (Outcome.FAILURE, 500))
        self.assertNotIn("secreto", json.dumps(event, default=str))

    def test_catalogo_inexistente_es_404(self):
        with mock.patch.object(catalog_service, "get_catalog", mock.Mock(side_effect=HTTPException(status_code=404, detail="Catalogo no encontrado"))):
            with self.assertRaises(HTTPException) as caught:
                self.call(body(CURRENT, CURRENT))

        self.assertEqual(caught.exception.status_code, 404)

    def test_la_edicion_individual_conserva_su_contrato(self):
        route = next(r for r in routes.router.routes if r.path == "/catalogs/{catalog_id}/fields/{campo_id}" and "PUT" in r.methods)

        self.assertEqual(route.endpoint.__name__, "update_catalog_field")


if __name__ == "__main__":
    unittest.main()
