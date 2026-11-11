"""Paso C: `objective_integrity` cableado al backend real para catalogos de OBJETIVOS (create-table, DELETE, PUT de tipo, cancelar pendientes, lote) bajo la fila de control. BigQuery simulado con
estado (fields_world.py); sin red. Un catalogo NORMAL nunca pasa por estas reglas.

    python -m unittest discover -s tests -p "test_objective_wiring.py" -v
"""

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("FTP_HOST", "ftp.test")
os.environ.setdefault("FTP_USER", "user")
os.environ.setdefault("FTP_PASSWORD", "pass")

from fields_world import CAT, CATALOG, FakeJob, field_row, install, routes  # noqa: E402

with mock.patch("google.cloud.bigquery.Client"):
    from fastapi import HTTPException

    from app.services import catalog_service as cs_mod
    from app.services import field_structure as fs
    from app.services import objective_integrity as oi
    from app.services import objective_rules as rules
    from app.services.audit_service import AuditAction
    from app.services.catalog_service import CatalogIntegrityRejection, ObjectiveRejection, catalog_service

STRING_ID, DATE_ID, NUM_ID = "s1", "d1", "n1"


def minimum():
    return [field_row(STRING_ID, "AGENCIA", "STRING", 1), field_row(DATE_ID, "MES", "DATE", 2), field_row(NUM_ID, "OBJETIVO", "NUMERIC", 3)]


def objective(case, rows, **kwargs):
    """Catalogo de OBJETIVOS sobre el BigQuery simulado."""

    client = install(case, rows, **kwargs)
    patcher = mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG, tipo_catalogo="objetivos"))
    patcher.start()
    case.addCleanup(patcher.stop)

    return client


def normal(case, rows, **kwargs):
    return install(case, rows, **kwargs)


def delete(campo_id):
    return catalog_service.deactivate_catalog_field(CAT, campo_id)


def put_type(campo_id, orden, tipo, etiqueta="Etiqueta"):
    return catalog_service.update_catalog_field(CAT, campo_id, etiqueta, tipo, False, orden)


def attempt(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except (HTTPException, fs.FieldStructureRejection) as rejection:
        return rejection


def detail(rejection):
    return rejection.detail


def code(rejection):
    return rejection.detail["code"]


def counts(client):
    return dict(oi.evaluate_objective_requirements(rules.objective_fields(client.active())).counts)


# --- reglas de servicio (sin BigQuery) -------------------------------------------------------------------------------------------------------

class RulesAdapter(unittest.TestCase):
    def test_solo_aplica_a_objetivos_el_resto_es_normal(self):
        self.assertTrue(rules.applies({"tipo_catalogo": "objetivos"}))

        for catalog in ({}, None, {"tipo_catalogo": None}, {"tipo_catalogo": "normal"}, {"tipo_catalogo": "otro"}):
            self.assertFalse(rules.applies(catalog))

    def test_las_filas_de_metadata_se_adaptan_sin_mutarse(self):
        rows = [{"campo_id": "a", "tipo": "date", "activo": True, "calculado": False}, {"campo_id": "b", "tipo": "NUMERIC", "calculo": {"v": 1}}]
        before = [dict(row) for row in rows]
        fields = rules.objective_fields(rows)

        self.assertEqual([(f.id, f.normalized_type, f.calculado) for f in fields], [("a", "DATE", False), ("b", "NUMERIC", True)])
        self.assertEqual(rows, before)

    def test_los_problemas_llevan_codigo_estable_estado_409_y_contexto(self):
        rows = minimum()
        removal = rules.removal_problem(rows, DATE_ID)
        readiness = rules.table_readiness_problem(rows[:2])

        self.assertEqual((removal.code, removal.status, removal.context), ("OBJECTIVE_REQUIRED_FIELD", 409, {"required_type": "DATE", "campo_id": DATE_ID}))
        self.assertEqual((readiness.code, readiness.status, readiness.context), ("OBJECTIVE_REQUIREMENTS_UNMET", 409, {"missing_types": ["NUMERIC"]}))
        self.assertEqual(set(removal.detail), {"code", "message", "required_type", "campo_id"})
        self.assertEqual(set(readiness.detail), {"code", "message", "missing_types"})
        self.assertIsNone(rules.removal_problem(rows + [field_row("d2", "MES2", "DATE", 4)], DATE_ID))

    def test_descartar_pendientes_se_evalua_uno_tras_otro(self):
        rows = [field_row("d1", "A", "DATE", 1), field_row("d2", "B", "DATE", 2), field_row("s", "S", "STRING", 3)]

        self.assertIsNone(rules.pending_discard_problem(rows, ["d1"]))
        self.assertEqual(rules.pending_discard_problem(rows, ["d1", "d2"]).code, "OBJECTIVE_REQUIRED_FIELD", "el segundo ya seria el ultimo DATE")

    def test_el_rechazo_es_un_catalog_integrity_rejection_con_detail_estable(self):
        rejection = ObjectiveRejection(rules.removal_problem(minimum(), DATE_ID))

        self.assertIsInstance(rejection, CatalogIntegrityRejection)
        self.assertEqual((rejection.status_code, rejection.code), (409, "OBJECTIVE_REQUIRED_FIELD"))
        self.assertIsInstance(rejection.detail, dict)

    def test_las_reglas_no_duplican_la_logica_de_conteo(self):
        import inspect

        source = inspect.getsource(rules)

        self.assertNotIn("COUNTIF", source.upper())
        self.assertNotIn("nombre_campo", source.replace("`nombre_campo`", ""), "la regla no mira nombres")


# --- DELETE -------------------------------------------------------------------------------------------------------------------------------------

class Delete(unittest.TestCase):
    def test_eliminar_el_ultimo_de_cada_tipo_requerido_409_y_no_se_escribe_nada(self):
        for campo_id, kind in ((STRING_ID, "STRING"), (DATE_ID, "DATE"), (NUM_ID, "NUMERIC")):
            with self.subTest(kind=kind):
                client = objective(self, minimum())
                rejection = attempt(delete, campo_id)

                self.assertIsInstance(rejection, ObjectiveRejection)
                self.assertEqual(rejection.status_code, 409)
                self.assertEqual(detail(rejection)["code"], "OBJECTIVE_REQUIRED_FIELD")
                self.assertEqual(detail(rejection)["required_type"], kind)
                self.assertEqual(detail(rejection)["campo_id"], campo_id)
                self.assertEqual(client.writes(), [])
                self.assertEqual(len(client.active()), 3)

    def test_eliminar_uno_de_varios_se_permite_bajo_el_control_con_la_version_leida(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])
        result = delete(DATE_ID)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})
        kinds = [call[0] for call in client.calls]

        self.assertEqual(kinds[:2], ["control_version", "delete"], "version de control leida ANTES de la transaccion de baja")
        self.assertEqual(client.controls[CAT], 1, "la baja bumpeo la fila de control (misma estrategia que el resto de mutaciones)")
        self.assertIn("AND version = @expected_version", client.calls[1][1])

    def test_dos_date_el_primero_si_el_segundo_ya_no(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])

        self.assertEqual(delete(DATE_ID)["status"], "ok")
        self.assertEqual(code(attempt(delete, "d2")), "OBJECTIVE_REQUIRED_FIELD")
        self.assertEqual(counts(client)["DATE"], 1)

    def test_eliminar_un_campo_irrelevante_bool_se_permite(self):
        client = objective(self, minimum() + [field_row("b1", "ACTIVO", "BOOL", 4)])

        self.assertEqual(delete("b1")["status"], "ok")
        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_eliminar_int64_no_es_un_requisito(self):
        client = objective(self, minimum() + [field_row("i1", "ENTERO", "INT64", 4)])

        self.assertEqual(delete("i1")["status"], "ok")
        self.assertEqual(len(client.active()), 3)

    def test_un_calculado_no_cuenta_el_normal_sigue_siendo_el_ultimo(self):
        rows = minimum() + [field_row("c1", "CALC", "NUMERIC", 4, calculo={"v": 1, "op": "ADD", "args": []})]
        client = objective(self, rows)

        self.assertEqual(code(attempt(delete, NUM_ID)), "OBJECTIVE_REQUIRED_FIELD")
        self.assertEqual(client.writes(), [])

    def test_eliminar_un_calculado_no_toma_el_control_ni_afecta_los_requisitos(self):
        rows = minimum() + [field_row("c1", "CALC", "NUMERIC", 4, calculo={"v": 1, "op": "ADD", "args": []})]
        client = objective(self, rows)

        with mock.patch.object(catalog_service, "_auto_sync_view", lambda cid: {"status": "ok"}):
            self.assertEqual(delete("c1")["status"], "ok")

        self.assertEqual([call[0] for call in client.calls if call[0] != "control_version"], ["plain_delete"])
        self.assertEqual(client.controls[CAT], 0)
        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_los_inactivos_no_cuentan(self):
        rows = minimum() + [field_row("d-old", "MES_OLD", "DATE", 4, activo=False)]
        client = objective(self, rows)

        self.assertEqual(code(attempt(delete, DATE_ID)), "OBJECTIVE_REQUIRED_FIELD", "el DATE inactivo no protege al activo")
        self.assertEqual(len(client.active()), 3)

    def test_catalogo_incompleto_no_se_bloquea_por_lo_que_ya_faltaba(self):
        client = objective(self, [field_row("s", "A", "STRING", 1), field_row("b", "FLAG", "BOOL", 2)])    # faltan DATE y NUMERIC

        self.assertEqual(delete("b")["status"], "ok")
        self.assertEqual(code(attempt(delete, "s")), "OBJECTIVE_REQUIRED_FIELD", "eliminar el unico STRING empeora un requisito que SI existe")
        self.assertEqual(len(client.active()), 1)

    def test_catalogo_vacio_y_campo_inexistente_es_404_sin_escribir(self):
        client = objective(self, [])

        rejection = attempt(delete, "no-existe")

        self.assertEqual(rejection.status_code, 404)
        self.assertEqual(rejection.detail, "Campo no encontrado")
        self.assertEqual(client.active(), [])

    def test_baja_de_un_campo_de_otro_catalogo_no_aplica(self):
        client = objective(self, minimum() + [field_row("x-ajeno", "AJENO", "DATE", 1, catalogo_id="otro")])

        self.assertEqual(attempt(delete, "x-ajeno").status_code, 404)
        self.assertEqual(len(client.active()), 3)

    def test_control_ausente_es_field_structure_control_missing_y_no_se_crea(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])
        client.controls.pop(CAT)

        rejection = attempt(delete, DATE_ID)

        self.assertIsInstance(rejection, fs.FieldStructureRejection)
        self.assertEqual((rejection.status_code, code(rejection)), (500, "FIELD_STRUCTURE_CONTROL_MISSING"))
        self.assertEqual(len(client.active()), 4)
        self.assertNotIn(CAT, client.controls, "no se crea de forma perezosa")

    def test_un_conflicto_de_infraestructura_no_se_confunde_con_la_regla_funcional(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])
        client.hooks["before_control"] = lambda c: setattr(c, "control_version", c.control_version + 1)       # otra transaccion confirmo despues de la instantanea

        rejection = attempt(delete, DATE_ID)

        self.assertIsInstance(rejection, fs.FieldStructureRejection)
        self.assertEqual((rejection.status_code, code(rejection)), (409, "FIELD_STRUCTURE_CONFLICT"))
        self.assertNotEqual(code(rejection), "OBJECTIVE_REQUIRED_FIELD")
        self.assertEqual(len(client.active()), 4, "transaccion revertida: no se escribio nada")

    def test_la_decision_usa_la_lectura_fresca_y_no_el_cache(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])
        reads = []

        def fresh(cid):
            reads.append("fresh")

            return [dict(r, calculado=False, calculo=None) for r in client.active(cid)]

        with mock.patch.object(catalog_service, "get_catalog_fields", fresh):
            delete(DATE_ID)

        self.assertEqual(reads, ["fresh"], "una sola lectura de campos (reutilizada para integridad, imagenes y dependencias)")

    def test_el_mensaje_nombra_el_tipo_sin_mostrar_nombres_de_campo(self):
        client = objective(self, minimum())
        message = detail(attempt(delete, DATE_ID))["message"]

        self.assertIn("DATE", message)
        self.assertNotIn("MES", message)
        self.assertEqual(client.writes(), [])


# --- PUT ---------------------------------------------------------------------------------------------------------------------------------------

class Put(unittest.TestCase):
    def test_unico_date_a_string_se_rechaza(self):
        client = objective(self, minimum())

        for new_type in ("STRING", "DATETIME", "NUMERIC", "INT64"):
            with self.subTest(new_type=new_type):
                rejection = attempt(put_type, DATE_ID, 2, new_type)

                self.assertIsInstance(rejection, ObjectiveRejection)
                self.assertEqual((rejection.status_code, code(rejection), detail(rejection)["required_type"]), (409, "OBJECTIVE_REQUIRED_FIELD", "DATE"))

        self.assertEqual(client.writes(), [])
        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_unico_string_numeric_cambio_de_tipo_se_rechaza(self):
        objective(self, minimum())

        self.assertEqual(detail(attempt(put_type, STRING_ID, 1, "DATE"))["required_type"], "STRING")
        self.assertEqual(detail(attempt(put_type, NUM_ID, 3, "INT64"))["required_type"], "NUMERIC")

    def test_uno_de_dos_date_se_puede_cambiar_y_toma_el_control_con_la_version(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])
        result = put_type("d2", 4, "STRING")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(counts(client), {"STRING": 2, "DATE": 1, "NUMERIC": 1})
        self.assertEqual([call[0] for call in client.calls][:2], ["control_version", "put"])
        self.assertIn("AND version = @expected_version", client.calls[1][1])

    def test_mismo_tipo_con_otra_etiqueta_no_toma_el_control(self):
        client = objective(self, minimum())

        put_type(DATE_ID, 2, "DATE", etiqueta="Nueva etiqueta")

        self.assertEqual([call[0] for call in client.calls if call[0] != "control_version"], ["update"], "sentencia simple, sin transaccion")
        self.assertEqual(client.controls[CAT], 0)

    def test_cambio_de_etiqueta_obligatorio_o_tipo_irrelevante_no_toma_el_control(self):
        client = objective(self, minimum() + [field_row("b1", "FLAG", "BOOL", 4)])

        put_type("b1", 4, "BOOL", etiqueta="X")

        self.assertEqual(client.controls[CAT], 0)

    def test_tipo_irrelevante_a_irrelevante_se_permite_con_el_control(self):
        client = objective(self, minimum() + [field_row("b1", "FLAG", "BOOL", 4)])

        self.assertEqual(put_type("b1", 4, "INT64")["status"], "ok")
        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_un_cambio_que_repara_un_requisito_faltante_se_permite(self):
        client = objective(self, [field_row("s", "A", "STRING", 1), field_row("d", "M", "DATE", 2), field_row("i", "V", "INT64", 3)])

        self.assertEqual(put_type("i", 3, "NUMERIC")["status"], "ok")
        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_no_empeorar_cambiar_un_irrelevante_en_un_catalogo_incompleto_se_permite(self):
        objective(self, [field_row("s", "A", "STRING", 1), field_row("b", "FLAG", "BOOL", 2)])

        self.assertEqual(put_type("b", 2, "TIMESTAMP")["status"], "ok")
        self.assertEqual(code(attempt(put_type, "s", 1, "DATE")), "OBJECTIVE_REQUIRED_FIELD")

    def test_orden_y_tipo_a_la_vez_una_sola_transaccion(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])

        put_type("d2", 9, "STRING")

        puts = [call for call in client.calls if call[0] == "put"]

        self.assertEqual(len(puts), 1)
        self.assertEqual(sum(1 for call in client.calls if call[0] in ("script", "reorder", "delete", "discard")), 0)
        self.assertEqual(client.orders()["d2"], 9)
        self.assertEqual(client.controls[CAT], 1, "una sola vez la fila de control")

    def test_solo_orden_mantiene_el_control_de_siempre_sin_comparar_version(self):
        client = objective(self, minimum())

        put_type(DATE_ID, 9, "DATE")

        put_call = next(call for call in client.calls if call[0] == "put")

        self.assertNotIn("expected_version", put_call[1])

    def test_el_rechazo_funcional_ocurre_antes_de_cualquier_escritura_o_transaccion(self):
        client = objective(self, minimum())

        attempt(put_type, DATE_ID, 9, "STRING")                          # orden Y tipo cambian, pero el tipo rompe el requisito

        self.assertEqual([call[0] for call in client.calls], ["control_version"])
        self.assertEqual(client.orders()[DATE_ID], 2)

    def test_un_calculado_se_edita_como_siempre_y_no_cambia_requisitos(self):
        rows = minimum() + [field_row("c1", "CALC", "NUMERIC", 4, calculo={"v": 1, "op": "ADD", "args": []})]
        client = objective(self, rows)

        with mock.patch.object(catalog_service, "_update_calculated_field", lambda *a, **k: {"status": "ok"}):
            self.assertEqual(catalog_service.update_catalog_field(CAT, "c1", "Etiqueta", None, False, 4)["status"], "ok")

        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_la_conversion_normal_calculado_sigue_rechazada_sin_ampliar_la_capacidad(self):
        client = objective(self, minimum())

        rejection = attempt(catalog_service.update_catalog_field, CAT, NUM_ID, "E", "NUMERIC", False, 3, {"v": 1, "op": "ADD", "args": []})

        self.assertEqual((rejection.status_code, rejection.code), (409, "calculated_conversion"))
        self.assertEqual(client.writes(), [])

    def test_control_ausente_en_un_put_protegido(self):
        client = objective(self, minimum())
        client.controls.pop(CAT)

        rejection = attempt(put_type, DATE_ID, 2, "DATE")

        self.assertEqual(code(rejection), "FIELD_STRUCTURE_CONTROL_MISSING")


# --- create-table ----------------------------------------------------------------------------------------------------------------------------

class CreateTable(unittest.TestCase):
    def ddl(self, client):
        """El doble no ejecuta DDL: se registra `CREATE TABLE` y se devuelve un job vacio."""

        original = client.query
        statements = []

        def query(sql, job_config=None):
            text = " ".join(sql.split())

            if text.upper().startswith(("CREATE ", "ALTER ")):
                statements.append(text)

                return FakeJob()

            return original(sql, job_config)

        client.query = query

        return statements

    def create(self):
        return catalog_service._create_or_update_table(CAT)

    def test_catalogo_vacio_no_crea_la_tabla_y_informa_los_tres_faltantes(self):
        client = objective(self, [], calculated=False)
        statements = self.ddl(client)
        rejection = attempt(self.create)

        self.assertIsInstance(rejection, ObjectiveRejection)
        self.assertEqual((rejection.status_code, code(rejection)), (409, "OBJECTIVE_REQUIREMENTS_UNMET"))
        self.assertEqual(detail(rejection)["missing_types"], ["STRING", "DATE", "NUMERIC"])
        self.assertEqual(statements, [])

    def test_falta_cada_tipo_no_crea_la_tabla(self):
        for missing in ("STRING", "DATE", "NUMERIC"):
            with self.subTest(missing=missing):
                rows = [row for row in minimum() if {"s1": "STRING", "d1": "DATE", "n1": "NUMERIC"}[row["campo_id"]] != missing]
                client = objective(self, rows, calculated=False)
                statements = self.ddl(client)
                rejection = attempt(self.create)

                self.assertEqual(detail(rejection)["missing_types"], [missing])
                self.assertEqual(statements, [])

    def test_cumplido_se_crea_la_tabla(self):
        client = objective(self, minimum(), calculated=False)
        statements = self.ddl(client)
        catalog_service._fetch_table = lambda ref: None

        try:
            self.create()
        except Exception as error:                       # el DDL de la tabla ya se emitio; lo posterior no es parte de esta prueba
            self.assertNotIsInstance(error, (ObjectiveRejection, HTTPException), error)

        self.assertTrue(any(text.upper().startswith("CREATE") for text in statements), statements)

    def test_incremental_string_date_numeric_la_tabla_solo_con_los_tres(self):
        client = objective(self, [], calculated=False)
        statements = self.ddl(client)
        steps = []

        for row in minimum():
            catalog_service.create_catalog_field(CAT, row["nombre_campo"], row["etiqueta"], row["tipo"], False, row["orden"], "u", check_physical=False)
            steps.append(code(attempt(self.create)) if isinstance(attempt(self.create), HTTPException) else "created")

        self.assertEqual(steps[:2], ["OBJECTIVE_REQUIREMENTS_UNMET", "OBJECTIVE_REQUIREMENTS_UNMET"])
        self.assertEqual(len(client.active()), 3)
        self.assertTrue(statements, "con los tres requisitos la tabla se crea")

    def test_calculados_inactivos_int64_y_otros_tipos_no_cumplen(self):
        rows = [
            field_row("s", "A", "STRING", 1), field_row("d", "M", "DATE", 2),
            field_row("i", "V", "INT64", 3), field_row("n-old", "O", "NUMERIC", 4, activo=False), field_row("c", "C", "NUMERIC", 5, calculo={"v": 1}),
        ]
        client = objective(self, rows, calculated=False)
        statements = self.ddl(client)
        rejection = attempt(self.create)

        self.assertEqual(detail(rejection)["missing_types"], ["NUMERIC"])
        self.assertEqual(statements, [])

    def test_el_rechazo_se_audita_con_el_codigo_estable(self):
        objective(self, [], calculated=False)
        events = []

        with mock.patch.object(routes.audit_service, "event", lambda *a, **k: events.append((a, k))), \
             mock.patch.object(routes, "authorize_catalog", lambda *a, **k: SimpleNamespace(organization_id="orgA")):
            rejection = attempt(routes.create_catalog_table, CAT, {"usuario_id": "u", "email": "e", "roles": []})

        self.assertIsInstance(rejection, ObjectiveRejection)
        action = events[-1][0][1]

        self.assertEqual(action, AuditAction.CREATE_OR_UPDATE_TABLE)
        self.assertEqual(events[-1][1]["metadata"], {"reason": "OBJECTIVE_REQUIREMENTS_UNMET"})
        self.assertEqual(events[-1][1]["status_code"], 409)

    def test_la_validacion_es_anterior_a_cualquier_ddl_y_no_toma_el_control(self):
        client = objective(self, [], calculated=False)
        self.ddl(client)

        attempt(self.create)

        self.assertEqual([call[0] for call in client.calls], [], "sin lectura de control ni transaccion: un DDL no cabe en una transaccion y la regla cumplida no se puede perder")


# --- cancelar pendientes -----------------------------------------------------------------------------------------------------------------

class CancelPending(unittest.TestCase):
    def setUp(self):
        self.physical = {"REGISTRO_ID", "AGENCIA", "MES", "OBJETIVO"}

    def world(self, rows, is_objective=True):
        client = (objective if is_objective else normal)(self, rows, calculated=False)
        owner = {"managed_by": "catalog-manager", "catalogo_id": CAT}
        table = lambda: SimpleNamespace(labels=owner, table_type="TABLE", schema=[SimpleNamespace(name=name, field_type="STRING") for name in sorted(self.physical)])

        for patcher in (
            mock.patch.object(catalog_service, "_fetch_table", lambda ref: table()),
            mock.patch.object(catalog_service, "get_catalog_any_status", lambda cid: dict(CATALOG, borrado_estado=None)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        return client

    def test_descartar_pendientes_que_no_afectan_requisitos_se_permite_bajo_el_control(self):
        client = self.world(minimum() + [field_row("n2", "META2", "NUMERIC", 4), field_row("b1", "FLAG", "BOOL", 5)])
        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "pending_fields_discarded")
        self.assertEqual(sorted(result["removed_fields"]), ["FLAG", "META2"])
        self.assertEqual([call[0] for call in client.calls][:2], ["control_version", "discard"])
        self.assertEqual(client.controls[CAT], 1)
        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})

    def test_descartar_el_unico_date_activo_que_es_pendiente_se_rechaza(self):
        # El DATE original (MES) se desactivo; el DATE activo es uno nuevo SIN columna fisica: descartarlo dejaria DATE = 0.
        rows = [field_row(STRING_ID, "AGENCIA", "STRING", 1), field_row("d-old", "MES", "DATE", 2, activo=False), field_row(NUM_ID, "OBJETIVO", "NUMERIC", 3), field_row("d-new", "MES_NUEVO", "DATE", 4)]
        client = self.world(rows)
        rejection = attempt(catalog_service.cancel_pending_changes, CAT)

        self.assertIsInstance(rejection, ObjectiveRejection)
        self.assertEqual((rejection.status_code, code(rejection), detail(rejection)["required_type"]), (409, "OBJECTIVE_REQUIRED_FIELD", "DATE"))
        self.assertEqual(client.writes(), [])
        self.assertEqual(counts(client)["DATE"], 1)

    def test_conflicto_de_version_en_el_descarte_es_field_structure_conflict(self):
        client = self.world(minimum() + [field_row("b1", "FLAG", "BOOL", 5)])
        client.hooks["before_begin"] = lambda c: c.controls.__setitem__(CAT, c.controls[CAT] + 1)            # otra mutacion confirmada despues de leer la version

        rejection = attempt(catalog_service.cancel_pending_changes, CAT)

        self.assertEqual((rejection.status_code, code(rejection)), (409, "FIELD_STRUCTURE_CONFLICT"))
        self.assertEqual(len(client.active()), 4)

    def test_catalogo_normal_descarta_como_siempre_sin_control(self):
        client = self.world(minimum() + [field_row("b1", "FLAG", "BOOL", 5)], is_objective=False)
        deleted = []
        original = client.query

        def query(sql, job_config=None):
            text = " ".join(sql.split())

            if text.startswith("DELETE FROM"):
                deleted.append(text)

                return FakeJob(affected=1)

            return original(sql, job_config)

        client.query = query
        result = catalog_service.cancel_pending_changes(CAT)

        self.assertEqual(result["mode"], "pending_fields_discarded")
        self.assertEqual(len(deleted), 1)
        self.assertNotIn("catalog_field_structure_control", deleted[0])
        self.assertNotIn("control_version", [call[0] for call in client.calls])


# --- lote: incremental (D3) -----------------------------------------------------------------------------------------------------------------

class Batch(unittest.TestCase):
    def add(self, *kinds, start=1):
        body = {"fields": [{"client_id": f"c{i}", "nombre_campo": f"CAMPO_{kind}_{start + i}", "etiqueta": kind.title(), "tipo": kind, "orden": start + i} for i, kind in enumerate(kinds)]}

        return catalog_service.create_catalog_fields_batch(CAT, body)

    def test_construccion_incremental_nunca_se_rechaza_por_estar_incompleto(self):
        client = objective(self, [])

        self.assertEqual(self.add("STRING")["objective_requirements"]["missing_types"], ["DATE", "NUMERIC"])
        self.assertEqual(self.add("DATE", start=2)["objective_requirements"]["missing_types"], ["NUMERIC"])

        final = self.add("NUMERIC", start=3)["objective_requirements"]

        self.assertTrue(final["is_valid"])
        self.assertEqual(final["missing_types"], [])
        self.assertEqual(len(client.active()), 3)

    def test_un_lote_con_solo_calculados_o_irrelevantes_informa_lo_que_falta(self):
        objective(self, [])
        result = self.add("BOOL", "INT64")

        self.assertEqual(result["objective_requirements"]["missing_types"], ["STRING", "DATE", "NUMERIC"])

    def test_catalogo_normal_no_agrega_la_clave(self):
        normal(self, [])

        self.assertNotIn("objective_requirements", self.add("STRING"))

    def test_el_lote_no_empeora_ni_bloquea_un_catalogo_ya_valido(self):
        objective(self, minimum())

        self.assertTrue(self.add("BOOL", start=4)["objective_requirements"]["is_valid"])


# --- catalogo NORMAL: no regresion ----------------------------------------------------------------------------------------------------------

class NormalCatalogUnchanged(unittest.TestCase):
    def test_eliminar_el_ultimo_date_se_permite_con_la_sentencia_simple_de_siempre(self):
        client = normal(self, minimum())

        with mock.patch.object(rules, "removal_problem", side_effect=AssertionError("normal no pasa por objetivos")):
            self.assertEqual(delete(DATE_ID)["status"], "ok")

        self.assertEqual([call[0] for call in client.calls], ["plain_delete"])
        self.assertEqual(client.controls[CAT], 0)
        self.assertNotIn("control_version", [call[0] for call in client.calls])

    def test_cambiar_el_tipo_del_unico_date_se_permite_sin_control(self):
        client = normal(self, minimum())

        with mock.patch.object(rules, "type_change_problem", side_effect=AssertionError("normal no pasa por objetivos")):
            self.assertEqual(put_type(DATE_ID, 2, "STRING")["status"], "ok")

        self.assertEqual([call[0] for call in client.calls], ["update"])
        self.assertEqual(client.controls[CAT], 0)

    def test_crear_tabla_no_consulta_los_requisitos(self):
        client = normal(self, [], calculated=False)
        original = client.query
        client.query = lambda sql, job_config=None: FakeJob() if " ".join(sql.split()).upper().startswith(("CREATE ", "ALTER ")) else original(sql, job_config)
        catalog_service._fetch_table = lambda ref: None

        with mock.patch.object(rules, "table_readiness_problem", side_effect=AssertionError("normal no pasa por objetivos")):
            try:
                catalog_service._create_or_update_table(CAT)
            except AssertionError as error:
                self.fail(str(error))
            except Exception:                           # el DDL ya no es parte de esta prueba
                pass

    def test_la_metadata_anterior_sin_tipo_se_comporta_como_normal(self):
        client = install(self, minimum())            # CATALOG de fields_world no trae tipo_catalogo

        self.assertEqual(delete(DATE_ID)["status"], "ok")
        self.assertEqual([call[0] for call in client.calls], ["plain_delete"])

    def test_catalogo_normal_con_tipo_explicito_normal(self):
        client = install(self, minimum())

        with mock.patch.object(catalog_service, "get_catalog", lambda cid: dict(CATALOG, tipo_catalogo="normal")):
            self.assertEqual(delete(DATE_ID)["status"], "ok")

        self.assertEqual([call[0] for call in client.calls], ["plain_delete"])


# --- concurrencia ----------------------------------------------------------------------------------------------------------------------------

class Concurrency(unittest.TestCase):
    def two_dates(self):
        return minimum() + [field_row("d2", "MES2", "DATE", 4)]

    def test_delete_contra_delete_dos_date_nunca_quedan_en_cero(self):
        client = objective(self, self.two_dates())
        outcome = {}

        # A empieza (leyo 2 DATE, version 0). ANTES de que su transaccion empiece, B confirma la baja del otro DATE.
        client.hooks["before_begin"] = lambda c: outcome.setdefault("b", attempt(delete, "d2"))
        a = attempt(delete, DATE_ID)

        self.assertEqual(outcome["b"]["status"], "ok", "B gano")
        self.assertEqual((a.status_code, code(a)), (409, "FIELD_STRUCTURE_CONFLICT"), "A reevalua: conflicto de infraestructura, no regla funcional")
        self.assertEqual(counts(client)["DATE"], 1)
        self.assertEqual(code(attempt(delete, DATE_ID)), "OBJECTIVE_REQUIRED_FIELD", "al reintentar, A ya ve un solo DATE y se rechaza por la regla funcional")
        self.assertEqual(counts(client)["DATE"], 1)

    def test_delete_contra_delete_con_el_control_ya_tomado_gana_el_primero_en_confirmar(self):
        client = objective(self, self.two_dates())
        outcome = {}

        client.hooks["after_control"] = lambda c: outcome.setdefault("b", attempt(delete, "d2"))              # B intenta entrar mientras A tiene el control
        a = attempt(delete, DATE_ID)

        self.assertEqual(a["status"], "ok")
        self.assertEqual((outcome["b"].status_code, code(outcome["b"])), (409, "FIELD_STRUCTURE_CONFLICT"))
        self.assertEqual(counts(client)["DATE"], 1)

    def test_put_de_tipo_contra_delete_del_otro_date(self):
        client = objective(self, self.two_dates())
        outcome = {}

        client.hooks["before_begin"] = lambda c: outcome.setdefault("delete", attempt(delete, "d2"))
        put = attempt(put_type, DATE_ID, 2, "STRING")

        self.assertEqual(outcome["delete"]["status"], "ok")
        self.assertEqual(code(put), "FIELD_STRUCTURE_CONFLICT")
        self.assertEqual(counts(client)["DATE"], 1)

    def test_put_contra_put_dos_cambios_que_individualmente_parecen_validos(self):
        client = objective(self, self.two_dates())
        outcome = {}

        client.hooks["before_begin"] = lambda c: outcome.setdefault("b", attempt(put_type, "d2", 4, "STRING"))
        a = attempt(put_type, DATE_ID, 2, "STRING")

        self.assertEqual(outcome["b"]["status"], "ok")
        self.assertEqual(code(a), "FIELD_STRUCTURE_CONFLICT")
        self.assertEqual(counts(client)["DATE"], 1)
        self.assertEqual(code(attempt(put_type, DATE_ID, 2, "STRING")), "OBJECTIVE_REQUIRED_FIELD", "tras reintentar ve la verdad: ya es el ultimo")

    def test_delete_contra_lote_el_lote_cambio_la_estructura_y_la_decision_se_reevalua(self):
        client = objective(self, self.two_dates())
        outcome = {}

        client.hooks["before_begin"] = lambda c: outcome.setdefault("batch", catalog_service.create_catalog_fields_batch(
            CAT, {"fields": [{"client_id": "c1", "nombre_campo": "BANDERA", "etiqueta": "Bandera", "tipo": "BOOL", "orden": 9}]}))
        a = attempt(delete, DATE_ID)

        self.assertEqual(outcome["batch"]["status"], "created")
        self.assertEqual(code(a), "FIELD_STRUCTURE_CONFLICT", "el lote (que bumpea el control) invalida la decision tomada con el estado anterior")
        self.assertEqual(counts(client)["DATE"], 2)
        self.assertEqual(delete(DATE_ID)["status"], "ok", "tras reintentar con el estado actual sigue habiendo otro DATE")
        self.assertEqual(counts(client)["DATE"], 1)

    def test_create_table_contra_baja_permitida_la_estructura_sigue_cumpliendo(self):
        client = objective(self, self.two_dates(), calculated=False)
        original = client.query

        def query(sql, job_config=None):
            text = " ".join(sql.split())

            if text.upper().startswith(("CREATE ", "ALTER ")):
                attempt(delete, "d2")                          # baja permitida (queda otro DATE) mientras se materializa la tabla

                return FakeJob()

            return original(sql, job_config)

        client.query = query
        catalog_service._fetch_table = lambda ref: None

        try:
            catalog_service._create_or_update_table(CAT)
        except Exception as error:
            self.assertNotIsInstance(error, ObjectiveRejection)

        self.assertTrue(oi.evaluate_objective_requirements(rules.objective_fields(client.active())).is_valid, "ninguna operacion protegida puede deshacer una estructura ya cumplida")

    def test_muchas_bajas_en_secuencia_siempre_dejan_al_menos_uno_de_cada_tipo(self):
        rows = minimum() + [field_row(f"d{n}", f"MES{n}", "DATE", 10 + n) for n in range(2, 5)]
        client = objective(self, rows)

        for campo_id in [r["campo_id"] for r in rows]:
            attempt(delete, campo_id)

            self.assertTrue(oi.evaluate_objective_requirements(rules.objective_fields(client.active())).is_valid, campo_id)

        self.assertEqual(counts(client), {"STRING": 1, "DATE": 1, "NUMERIC": 1})


# --- conflicto de infraestructura: variantes del mensaje de BigQuery ------------------------------------------------------------------------------

class ConflictMessages(unittest.TestCase):
    def test_todas_las_variantes_conocidas_son_conflicto_de_estructura(self):
        for message in (
            "Transaction is aborted due to concurrent update against table base-maestra-gn.catalog_manager.catalogos_campos",
            "400 Query error: Could not serialize access to table base-maestra-gn:catalog_manager_dev.catalog_field_structure_control due to concurrent update at [27:11]",
            "Too many DML statements outstanding against table x, limit is 20",
            "User-defined exception: FIELD_STRUCTURE_CONFLICT",
        ):
            with self.subTest(message=message[:50]):
                self.assertTrue(catalog_service._is_structure_conflict(RuntimeError(message)))

    def test_otros_errores_no_se_disfrazan_de_conflicto(self):
        self.assertFalse(catalog_service._is_structure_conflict(RuntimeError("Syntax error: unexpected keyword")))


# --- auditoria de los rechazos (rutas) -----------------------------------------------------------------------------------------------------------

class RouteAudit(unittest.TestCase):
    USER = {"usuario_id": "u", "email": "e@example.invalid", "roles": []}

    def audited(self, call):
        events = []

        with mock.patch.object(routes.audit_service, "event", lambda *a, **k: events.append((a, k))),              mock.patch.object(routes, "authorize_catalog", lambda *a, **k: SimpleNamespace(organization_id="orgA")):
            rejection = attempt(call)

        return rejection, events

    def test_delete_rechazado_queda_auditado_como_rejected_con_el_codigo_estable(self):
        objective(self, minimum())
        rejection, events = self.audited(lambda: routes.delete_catalog_field(CAT, DATE_ID, self.USER))

        self.assertEqual(rejection.detail["code"], "OBJECTIVE_REQUIRED_FIELD")
        (args, kwargs), = events

        self.assertEqual(args[1], AuditAction.DELETE_FIELD)
        self.assertEqual((kwargs["status_code"], kwargs["metadata"]), (409, {"reason": "OBJECTIVE_REQUIRED_FIELD"}))
        self.assertNotIn("MES", str(kwargs), "sin nombres de campo ni mensajes en la auditoria")

    def test_put_rechazado_queda_auditado_como_rejected_con_el_codigo_estable(self):
        objective(self, minimum())
        rejection, events = self.audited(lambda: routes.update_catalog_field(CAT, DATE_ID, {"etiqueta": "E", "tipo": "STRING", "obligatorio": False, "orden": 2}, self.USER))

        self.assertEqual(rejection.detail["code"], "OBJECTIVE_REQUIRED_FIELD")
        (args, kwargs), = events

        self.assertEqual(args[1], AuditAction.UPDATE_FIELD)
        self.assertEqual(kwargs["metadata"], {"reason": "OBJECTIVE_REQUIRED_FIELD"})

    def test_un_conflicto_de_infraestructura_no_se_audita_como_regla_funcional(self):
        client = objective(self, minimum() + [field_row("d2", "MES2", "DATE", 4)])
        client.hooks["before_control"] = lambda c: setattr(c, "control_version", c.control_version + 1)

        rejection, events = self.audited(lambda: routes.delete_catalog_field(CAT, DATE_ID, self.USER))

        self.assertEqual(rejection.detail["code"], "FIELD_STRUCTURE_CONFLICT")
        self.assertEqual([kwargs.get("metadata") for _, kwargs in events if kwargs.get("metadata")], [])


if __name__ == "__main__":
    unittest.main()
