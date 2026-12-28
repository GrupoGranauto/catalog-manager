"""CAT-OBJETIVOS: modelo puro del plan de objetivos. Datos sinteticos, sin BigQuery ni red."""

import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app.services import objective_plan as op
from app.services import objective_plan_codec as codec
from app.services import objective_plan_schema as schema

ALL = frozenset({op.CONFIGURE, op.CAPTURE, op.PUBLISH, op.APPROVE, op.VOID, op.CORRECT_CLOSED, op.VIEW})
ana, beto, carla = op.Actor("ana", ALL), op.Actor("beto", ALL), op.Actor("carla", ALL)
ALLOWED = [(op.DESTINATION_PROJECT, op.PROPOSED_DATASET)]
JANUARY = op.Period("2030-01", date(2030, 1, 1), date(2030, 1, 31), "natural-1")
LOCAL = timezone(timedelta(hours=-7))           # America/Hermosillo no cambia de horario
OPEN = datetime(2030, 1, 31, 23, 59, tzinfo=LOCAL)
CLOSED = datetime(2030, 2, 1, 0, 0, tzinfo=LOCAL)
KEY = op.CellKey("2030-01", "sucursal", ("centro",), "unidades")


def configuration(version=1, approvers=frozenset()):
    return op.Configuration(version, (op.Dimension("sucursal", "Sucursal demo", "cat-demo"),), (op.Indicator("unidades", "Unidades", op.INTEGER),),
                            (op.Block("sucursal", "Por sucursal", ("unidades",)),), "natural-1", approvers=approvers, periods=(JANUARY,))


def plan(**kwargs):
    return op.create_plan("p1", "org-demo", op.DESTINATION_PROJECT, op.PROPOSED_DATASET, ALLOWED, configuration(**kwargs), ana, organization_approvers={"beto"})


def drafted(state, value="10", reason=None, actor=ana):
    version = state.drafts[("2030-01", "sucursal")].version if ("2030-01", "sucursal") in state.drafts else 0
    return op.save_draft(state, "2030-01", "sucursal", {KEY: value}, version, actor, reason, now=OPEN)


def approved(state, actor=beto, moment=OPEN):
    return op.approve(state, "2030-01", "sucursal", state.drafts[("2030-01", "sucursal")].version, actor, moment)


def publish(state, moment=OPEN, key="k1", actor=ana):
    return op.publish(state, JANUARY, "sucursal", key, [KEY], actor, moment)


class Rejections(unittest.TestCase):
    def assertCode(self, code, call, *args, **kwargs):
        with self.assertRaises(op.PlanError) as caught:
            call(*args, **kwargs)

        self.assertEqual(caught.exception.code, code)


class Approvals(Rejections):
    def test_publica_solo_lo_aprobado_por_alguien_distinto(self):
        state = drafted(plan())

        self.assertCode("PLAN_NOT_APPROVED", publish, state)
        self.assertCode("PLAN_APPROVER_NOT_CONFIGURED", approved, state, carla)

        state, batch = publish(approved(state))

        self.assertEqual((batch.approved_by, batch.cells), ("beto", 1))
        self.assertEqual(op.current(state)[KEY].value, 10)

    def test_el_capturista_no_aprueba_aunque_este_configurado(self):
        state = drafted(plan(), actor=beto)

        self.assertCode("PLAN_APPROVER_IS_CAPTURER", approved, state)

    def test_los_aprobadores_del_plan_sustituyen_a_los_de_la_organizacion(self):
        state = drafted(plan(approvers=frozenset({"carla"})))

        self.assertCode("PLAN_APPROVER_NOT_CONFIGURED", approved, state)
        self.assertEqual(approved(state, carla).drafts[("2030-01", "sucursal")].approved_by, "carla")

    def test_la_aprobacion_es_de_una_version_exacta(self):
        state = approved(drafted(plan()))

        self.assertCode("PLAN_NOT_APPROVED", publish, drafted(state, "11"))
        self.assertCode("PLAN_DRAFT_CONFLICT", op.approve, drafted(state, "11"), "2030-01", "sucursal", 1, beto, OPEN)

    def test_cambiar_aprobadores_o_configuracion_invalida_lo_aprobado(self):
        state = approved(drafted(plan()))

        for changed in (op.set_organization_approvers(state, {"carla"}, ana), op.reconfigure(state, configuration(2), ana, OPEN)):
            self.assertCode("PLAN_NOT_APPROVED", publish, changed)


class Closing(Rejections):
    def test_se_cierra_al_terminar_el_periodo_en_su_calendario(self):
        state = plan()

        self.assertFalse(op.is_closed(state, JANUARY, OPEN))
        self.assertTrue(op.is_closed(state, JANUARY, CLOSED))
        self.assertFalse(op.is_closed(state, JANUARY, datetime(2030, 2, 1, 6, 59, tzinfo=timezone.utc)))
        self.assertCode("PLAN_TIME_WITHOUT_ZONE", op.is_closed, state, JANUARY, datetime(2030, 2, 1))

    def test_corregir_un_periodo_cerrado_exige_motivo_aprobacion_y_permiso(self):
        self.assertCode("PLAN_REASON_REQUIRED", publish, approved(drafted(plan()), moment=CLOSED), CLOSED)

        state = approved(drafted(plan(), reason="ajuste demo"), moment=CLOSED)
        without = op.Actor("ana", ALL - {op.CORRECT_CLOSED})

        self.assertCode("PLAN_FORBIDDEN", publish, state, CLOSED, actor=without)

        state, _ = publish(state, CLOSED)

        self.assertEqual(op.current(state)[KEY].reason, "ajuste demo")

    def test_capturar_en_periodo_cerrado_exige_el_permiso_de_correccion(self):
        without = op.Actor("ana", ALL - {op.CORRECT_CLOSED})
        state = drafted(plan(), actor=without)   # abierto: capturar basta

        for changes in ({KEY: "12"}, {KEY: None}):
            self.assertCode("PLAN_FORBIDDEN", op.save_draft, state, "2030-01", "sucursal", changes, 1, without, now=CLOSED)

        saved = op.save_draft(state, "2030-01", "sucursal", {KEY: "12"}, 1, ana, "ajuste demo", now=CLOSED)

        self.assertEqual(saved.drafts[("2030-01", "sucursal")].version, 2)
        self.assertCode("PLAN_PERIOD_UNKNOWN", op.save_draft, state, "2031-01", "sucursal", {}, 0, ana, now=OPEN)

    def test_lo_aprobado_antes_del_cierre_no_autoriza_la_correccion(self):
        state = approved(drafted(plan(), reason="ajuste demo"))

        self.assertCode("PLAN_APPROVAL_STALE", publish, state, CLOSED)
        self.assertEqual(publish(approved(state, moment=CLOSED), CLOSED)[1].approved_by, "beto")

    def test_tras_corregir_las_celdas_vuelven_a_quedar_bloqueadas(self):
        state, _ = publish(approved(drafted(plan(), reason="ajuste demo"), moment=CLOSED), CLOSED)
        again = drafted(state, "12")

        self.assertCode("PLAN_NOT_APPROVED", publish, again, CLOSED, "k2")
        self.assertCode("PLAN_REASON_REQUIRED", publish, approved(again, moment=CLOSED), CLOSED, "k2")

    def test_aprobacion_de_anulacion_previa_al_cierre_no_sirve_despues(self):
        state, _ = publish(approved(drafted(plan())))
        state = op.approve_void(state, KEY, "demo", beto, OPEN)

        self.assertCode("PLAN_NOT_APPROVED", op.void_cell, state, KEY, "demo", "v1", ana, CLOSED)

    def test_zona_por_omision_configurable_y_validada(self):
        self.assertEqual(plan().configuration.calendar_timezone, "America/Hermosillo")
        tijuana = op.reconfigure(plan(), replace(configuration(2), calendar_timezone="America/Tijuana"), ana, OPEN)

        self.assertFalse(op.is_closed(tijuana, JANUARY, datetime(2030, 2, 1, 7, 30, tzinfo=timezone.utc)))
        self.assertTrue(op.is_closed(plan(), JANUARY, datetime(2030, 2, 1, 7, 30, tzinfo=timezone.utc)))
        self.assertCode("PLAN_CONFIGURATION_INVALID", op.reconfigure, plan(), replace(configuration(2), calendar_timezone="Marte/Base"), ana, OPEN)

    def test_anular_en_periodo_cerrado_necesita_aprobacion_ligada_al_motivo(self):
        state, _ = publish(approved(drafted(plan())))

        self.assertCode("PLAN_NOT_APPROVED", op.void_cell, state, KEY, "error demo", "v1", ana, CLOSED)

        state = op.approve_void(state, KEY, "error demo", beto, CLOSED)

        self.assertCode("PLAN_NOT_APPROVED", op.void_cell, state, KEY, "otro motivo", "v1", ana, CLOSED)
        self.assertCode("PLAN_NOT_APPROVED", op.void_cell, state, KEY, "error demo", "v1", beto, CLOSED)

        state = op.void_cell(state, KEY, "error demo", "v1", ana, CLOSED)

        self.assertNotIn(KEY, op.current(state))
        self.assertEqual(state.batches[-1].approved_by, "beto")
        self.assertEqual(state.void_approvals, ())

    def test_en_periodo_abierto_se_anula_con_motivo(self):
        state, _ = publish(approved(drafted(plan())))

        self.assertCode("PLAN_REASON_REQUIRED", op.void_cell, state, KEY, " ", "v1", ana, OPEN)
        self.assertNotIn(KEY, op.current(op.void_cell(state, KEY, "demo", "v1", ana, OPEN)))

    def test_quien_publico_no_aprueba_su_anulacion(self):
        state, _ = publish(approved(drafted(plan())), actor=beto)

        self.assertCode("PLAN_APPROVER_IS_CAPTURER", op.approve_void, state, KEY, "demo", beto, CLOSED)


def moved(state, moment, end=date(2030, 2, 28), **changes):
    """Reconfigura el plan con enero ampliado hasta `end`."""
    longer = replace(JANUARY, end=end, calendar_version="natural-2")
    version = state.configuration.version + 1
    return op.reconfigure(state, replace(configuration(version), calendar_version="natural-2", periods=(longer,), **changes), ana, moment), longer


class Reopening(Rejections):
    LATER = datetime(2030, 2, 10, 9, 0, tzinfo=LOCAL)
    limited = op.Actor("ana", ALL - {op.CORRECT_CLOSED})

    def publish(self, state, period, moment, actor=ana):
        return op.publish(state, period, "sucursal", "k1", [KEY], actor, moment)

    def test_ampliar_la_fecha_no_reabre_un_periodo_sin_publicaciones(self):
        state, longer = moved(drafted(plan()), self.LATER)

        self.assertFalse(op.is_closed(state, longer, self.LATER))
        self.assertCode("PLAN_FORBIDDEN", self.publish, approved(state, moment=self.LATER), longer, self.LATER, self.limited)
        self.assertCode("PLAN_REASON_REQUIRED", self.publish, approved(state, moment=self.LATER), longer, self.LATER)

    def test_cambiar_la_zona_o_quitar_y_volver_a_poner_el_periodo_tampoco(self):
        moment = datetime(2030, 2, 1, 1, 0, tzinfo=LOCAL)
        zone = op.reconfigure(plan(), replace(configuration(2), calendar_timezone="Pacific/Midway"), ana, moment)
        without = op.reconfigure(plan(), replace(configuration(2), periods=()), ana, self.LATER)
        back, longer = moved(without, self.LATER)

        self.assertCode("PLAN_FORBIDDEN", self.publish, approved(drafted(zone), moment=moment), JANUARY, moment, self.limited)
        self.assertCode("PLAN_FORBIDDEN", self.publish, approved(drafted(back), moment=self.LATER), longer, self.LATER, self.limited)

    def test_quitar_un_periodo_abierto_y_reponerlo_tras_su_fin_no_lo_reabre(self):
        without = op.reconfigure(plan(), replace(configuration(2), periods=()), ana, OPEN)
        again = op.reconfigure(without, replace(configuration(3), periods=()), ana, OPEN)
        back, longer = moved(again, self.LATER)

        self.assertCode("PLAN_FORBIDDEN", self.publish, approved(drafted(back), moment=self.LATER), longer, self.LATER, self.limited)

        soon, longer = moved(again, OPEN)

        self.assertEqual(self.publish(approved(drafted(soon), moment=self.LATER), longer, self.LATER, self.limited)[1].cells, 1)

    def test_una_fecha_sin_zona_se_rechaza_tambien_en_un_periodo_marcado(self):
        state, longer = moved(drafted(plan(), reason="demo"), self.LATER)
        naive = self.LATER.replace(tzinfo=None)

        self.assertCode("PLAN_TIME_WITHOUT_ZONE", approved, state, beto, naive)
        self.assertCode("PLAN_TIME_WITHOUT_ZONE", self.publish, approved(state, moment=self.LATER), longer, naive)
        self.assertCode("PLAN_TIME_WITHOUT_ZONE", op.reconfigure, plan(), replace(configuration(2), periods=()), ana, naive)

    def test_ampliar_un_periodo_abierto_no_lo_cierra(self):
        state, longer = moved(drafted(plan()), OPEN)

        self.assertEqual(self.publish(approved(state, moment=self.LATER), longer, self.LATER, self.limited)[1].cells, 1)

    def test_reabrir_exige_permiso_motivo_y_calendario_vigente(self):
        state, _ = moved(plan(), self.LATER)

        self.assertCode("PLAN_FORBIDDEN", op.reopen_period, state, "2030-01", "demo", self.limited, self.LATER)
        self.assertCode("PLAN_REASON_REQUIRED", op.reopen_period, state, "2030-01", " ", ana, self.LATER)
        self.assertCode("PLAN_PERIOD_UNKNOWN", op.reopen_period, state, "2031-01", "demo", ana, self.LATER)
        self.assertCode("PLAN_PERIOD_ENDED", op.reopen_period, plan(), "2030-01", "demo", ana, self.LATER)
        self.assertCode("PLAN_PERIOD_OPEN", op.reopen_period, plan(), "2030-01", "demo", ana, OPEN)

    def test_la_reapertura_deja_rastro_anula_aprobaciones_y_vuelve_a_cerrar(self):
        state, longer = moved(drafted(plan()), self.LATER)
        state = op.approve_reopen(approved(state, moment=self.LATER), "2030-01", "captura tardía demo", beto, self.LATER)
        state = op.reopen_period(state, "2030-01", " captura tardía demo ", ana, self.LATER)

        self.assertEqual({key: state.events[-1][key] for key in ("action", "actor", "plan_id", "organization_id", "period", "reason")},
                         {"action": "period_reopened", "actor": "ana", "plan_id": "p1", "organization_id": "org-demo", "period": "2030-01", "reason": "captura tardía demo"})
        self.assertCode("PLAN_NOT_APPROVED", self.publish, state, longer, self.LATER)
        self.assertCode("PLAN_PERIOD_OPEN", op.reopen_period, state, "2030-01", "demo", ana, self.LATER)

        ready = approved(state, moment=self.LATER)

        self.assertEqual(self.publish(ready, longer, self.LATER, self.limited)[1].approved_by, "beto")
        self.assertCode("PLAN_FORBIDDEN", self.publish, ready, longer, datetime(2030, 3, 1, 0, 0, tzinfo=LOCAL), self.limited)

    def test_un_periodo_con_publicaciones_no_se_reabre_ni_anulado(self):
        state, _ = publish(approved(drafted(plan())))
        voided = op.void_cell(state, KEY, "demo", "v1", ana, OPEN)

        for item in (state, voided):
            self.assertCode("PLAN_PERIOD_PUBLISHED", op.reopen_period, moved(item, self.LATER)[0], "2030-01", "demo", ana, self.LATER)


class Publication(Rejections):
    def test_repetir_la_clave_no_duplica_y_el_historial_reconstruye(self):
        state, first = publish(approved(drafted(plan())))
        again, second = publish(state)

        self.assertEqual((first, len(again.cells)), (second, 1))

        state, _ = publish(approved(drafted(state, "12")), OPEN + timedelta(seconds=30), "k2")

        self.assertEqual(op.current(state)[KEY].value, 12)
        self.assertEqual(op.current(state, OPEN)[KEY].value, 10)

    def test_destino_fuera_de_la_allowlist(self):
        self.assertCode("PLAN_DESTINATION_NOT_ALLOWED", op.create_plan, "p2", "org-demo", op.DESTINATION_PROJECT, "otro", ALLOWED, configuration(), ana)


class Bypasses(Rejections):
    def test_las_fechas_del_periodo_salen_del_calendario_del_plan(self):
        late = op.Period("2030-01", date(2030, 1, 1), date(2099, 1, 31), "natural-1")

        self.assertCode("PLAN_PERIOD_UNKNOWN", op.publish, approved(drafted(plan())), late, "sucursal", "k1", [KEY], ana, CLOSED)

    def test_cambiar_la_zona_no_reabre_un_periodo_publicado(self):
        state, _ = publish(approved(drafted(plan())))
        moment = datetime(2030, 2, 1, 1, 0, tzinfo=LOCAL)
        moved = op.reconfigure(state, replace(configuration(2), calendar_timezone="Pacific/Midway"), ana, OPEN)
        limited = op.Actor("ana", ALL - {op.CORRECT_CLOSED})

        self.assertFalse(op.is_closed(moved, JANUARY, moment))
        self.assertCode("PLAN_FORBIDDEN", op.void_cell, moved, KEY, "demo", "v1", limited, moment)
        self.assertCode("PLAN_NOT_APPROVED", op.void_cell, moved, KEY, "demo", "v1", ana, moment)

        again = approved(drafted(moved, "12"), moment=moment)

        self.assertCode("PLAN_FORBIDDEN", publish, again, moment, "k2", limited)
        self.assertCode("PLAN_REASON_REQUIRED", publish, again, moment, "k2")

    def test_una_pantalla_vieja_no_aprueba_el_borrador_siguiente(self):
        state, _ = publish(approved(drafted(plan())))

        self.assertCode("PLAN_DRAFT_CONFLICT", op.approve, state, "2030-01", "sucursal", 1, beto, OPEN)
        self.assertCode("PLAN_DRAFT_CONFLICT", op.approve, drafted(state, "12"), "2030-01", "sucursal", 1, beto, OPEN)

    def test_la_clave_no_sirve_para_otra_operacion(self):
        state, _ = publish(approved(drafted(plan())))

        self.assertCode("PLAN_IDEMPOTENCY_MISMATCH", publish, approved(drafted(state, "12")))
        self.assertCode("PLAN_IDEMPOTENCY_MISMATCH", op.void_cell, state, KEY, "demo", "k1", ana, OPEN)

    def test_quien_capturo_no_aprueba_la_anulacion(self):
        state, _ = publish(approved(drafted(plan(approvers=frozenset({"beto", "carla"})), actor=beto), carla))

        self.assertCode("PLAN_APPROVER_IS_CAPTURER", op.approve_void, state, KEY, "demo", beto, CLOSED)

    def test_el_motivo_del_descuadre_se_aprueba_con_el_borrador(self):
        state = approved(drafted(plan()))
        changed = op.save_draft(state, "2030-01", "sucursal", {}, 1, ana, reasons={"unidades": "demo"}, now=OPEN)

        self.assertCode("PLAN_NOT_APPROVED", publish, changed)
        self.assertEqual(publish(approved(changed))[1].reasons, (("unidades", "demo"),))


class Schema(unittest.TestCase):
    def test_solo_texto_en_el_destino_propuesto(self):
        statements = schema.statements()

        self.assertTrue(all(f"`{op.DESTINATION_PROJECT}.{op.PROPOSED_DATASET}." in sql for sql in statements))
        self.assertTrue(all(sql.startswith(("CREATE TABLE IF NOT EXISTS", "CREATE VIEW IF NOT EXISTS")) for sql in statements))

        with self.assertRaises(ValueError):
            schema.statements("x`; DROP")


    def test_las_vistas_de_bi_exponen_el_nombre_de_cada_llave(self):
        views = {sql.split("`")[1].rsplit("__", 1)[1]: sql for sql in schema.statements() if sql.startswith("CREATE VIEW")}

        for name in ("historial", "vigente"):
            for level in (1, 2):
                self.assertIn(f"JSON_VALUE(instantanea_{level}, '$.presentacion') AS nombre_{level}", views[name])

    def test_las_vistas_de_bi_muestran_organizacion_y_plan_sin_perder_filas(self):
        for sql in schema.statements("int_objetivos_dev", "catalog_manager_dev")[1:3]:
            self.assertIn("o.nombre AS organizacion_nombre, p.nombre AS plan_nombre", sql)
            self.assertEqual(sql.count("LEFT JOIN"), 2)
            self.assertIn(".catalog_manager_dev.organizaciones`", sql)
            self.assertIn(f".catalog_manager_dev.{schema.METADATA_PREFIX}_headers`", sql)
            self.assertNotIn(".catalog_manager.", sql)

    def test_cada_publicacion_congela_el_nombre_del_bloque_y_del_indicador(self):
        config = configuration()
        state, batch = publish(approved(drafted(plan())))
        cell = state.cells[-1]

        self.assertEqual(cell.names, (config.blocks[0].label, config.indicators[0].label))
        row = codec.cell_to_row(cell, batch)
        self.assertEqual((row["bloque_nombre"], row["indicador_nombre"]), cell.names)
        self.assertIsNone(codec.cell_to_row(replace(cell, names=()), batch)["bloque_nombre"])

    def test_la_vista_nissan_solo_toma_lo_que_sigue_la_convencion(self):
        view = schema.statements()[-1]

        self.assertIn("__vigente_nissan", view)
        self.assertIn(f"{schema.LEDGER}__vigente`", view)
        self.assertIn("r'^20[0-9]{2}-(0[1-9]|1[0-2])", view)
        self.assertIn("r'^(oficial|interno)'", view)

    def test_actualizar_una_bitacora_agrega_columnas_y_rehace_las_vistas(self):
        alter, *views = schema.upgrade_statements("int_objetivos_dev")

        self.assertIn("ADD COLUMN IF NOT EXISTS bloque_nombre STRING", alter)
        self.assertEqual(len(views), len(schema.statements()) - 1)
        self.assertTrue(all(sql.startswith("CREATE OR REPLACE VIEW") for sql in views))

    def test_una_clave_quitada_con_publicaciones_no_se_reutiliza(self):
        state, _ = publish(approved(drafted(plan())))
        other = replace(configuration(2), blocks=(op.Block("otro", "Otro", ("unidades",)),))
        state = op.reconfigure(state, other, ana, OPEN)

        with self.assertRaises(op.PlanError) as caught:
            op.reconfigure(state, configuration(3), ana, OPEN)

        self.assertEqual(caught.exception.code, "PLAN_CONFIGURATION_INVALID")


class RulesOf2312(Rejections):
    """Reglas aprobadas el 23-12-2026."""

    TOTAL = op.CellKey("2030-01", "canal", ("centro",), "unidades")

    def two_blocks(self, tolerance="0"):
        config = replace(configuration(), blocks=(op.Block("sucursal", "Por sucursal", ("unidades",)), op.Block("canal", "Por canal", ("unidades",))),
                         reconciliations=(op.Reconciliation("unidades", "sucursal", "canal", Decimal(tolerance)),))
        return op.create_plan("p2", "org-demo", op.DESTINATION_PROJECT, op.PROPOSED_DATASET, ALLOWED, config, ana, organization_approvers={"beto"})

    def codes(self, state, required=(KEY,)):
        return {(item["code"], item["blocking"]) for item in op.check_publication(state, state.drafts[("2030-01", "sucursal")], list(required))}

    def channel(self, state, value):
        state = op.save_draft(state, "2030-01", "canal", {self.TOTAL: value}, 0, ana, now=OPEN)
        state = op.approve(state, "2030-01", "canal", 1, beto, OPEN)
        return op.publish(state, JANUARY, "canal", "canal", [self.TOTAL], ana, OPEN)[0]

    def test_sin_bloque_de_referencia_queda_pendiente_de_cuadre_y_no_pide_motivo(self):
        state = drafted(self.two_blocks())

        self.assertEqual(self.codes(state), {("RECONCILIATION_PENDING", False)})
        self.assertEqual(publish(approved(state))[1].cells, 1)

    def test_un_cero_real_si_se_compara(self):
        state = drafted(self.channel(self.two_blocks(), "0"))

        self.assertEqual(self.codes(state), {("RECONCILIATION", True)})
        explained = op.save_draft(state, "2030-01", "sucursal", {KEY: "10"}, 1, ana, reasons={"unidades": "motivo demo"}, now=OPEN)
        self.assertEqual(self.codes(explained), {("RECONCILIATION", False)})

    def test_dentro_de_la_tolerancia_no_hay_aviso(self):
        self.assertEqual(self.codes(drafted(self.channel(self.two_blocks("2"), "8"))), set())

    def test_periodos_del_mismo_plan_no_se_solapan(self):
        overlapping = op.Period("2030-01b", date(2030, 1, 31), date(2030, 2, 28), "natural-1")

        self.assertCode("PLAN_PERIOD_OVERLAP", op.create_plan, "p3", "org-demo", op.DESTINATION_PROJECT, op.PROPOSED_DATASET, ALLOWED,
                        replace(configuration(), periods=(JANUARY, overlapping)), ana)
        self.assertCode("PLAN_PERIOD_OVERLAP", op.reconfigure, plan(), replace(configuration(2), periods=(JANUARY, overlapping)), ana, OPEN)
        self.assertEqual(plan().configuration.periods, (JANUARY,))          # otro plan puede usar las mismas fechas

    def test_la_variacion_mayor_al_umbral_avisa_sin_bloquear(self):
        state = publish(approved(drafted(plan())))[0]

        self.assertEqual(self.codes(drafted(state, "15")), set())                       # 50 % exacto no avisa
        self.assertEqual(self.codes(drafted(state, "16")), {("VARIATION", False)})

    def test_enteros_y_sin_negativos_salvo_configuracion(self):
        for value in ("1.5", "-1", "1" * 30, "0.0000000001"):
            with self.subTest(value=value):
                self.assertRaises(op.PlanError, drafted, plan(), value)

        decimal = replace(configuration(), indicators=(op.Indicator("unidades", "Unidades", op.DECIMAL),))
        state = op.create_plan("p4", "org-demo", op.DESTINATION_PROJECT, op.PROPOSED_DATASET, ALLOWED, decimal, ana, organization_approvers={"beto"})
        self.assertEqual(drafted(state, "1.5").drafts[("2030-01", "sucursal")].values[0][1], Decimal("1.5"))

    def test_una_configuracion_nueva_revalida_el_borrador_y_permite_vaciar_lo_invalido(self):
        state = approved(drafted(plan(), "10"))
        narrow = replace(configuration(2), indicators=(op.Indicator("unidades", "Unidades", op.INTEGER, maximum=Decimal(5)),))
        state = op.reconfigure(state, narrow, ana, OPEN)

        self.assertEqual(state.drafts[("2030-01", "sucursal")].approved_by, "")
        self.assertIn(("INVALID_CELL", True), self.codes(state))
        self.assertCode("PLAN_CHECKS_FAILED", approved, state)
        self.assertEqual(drafted(state, "").drafts[("2030-01", "sucursal")].values, ())

    def test_se_aprueba_solo_el_contenido_revisado(self):
        state = drafted(plan())
        digest = op.pending_approvals(state, beto)[0]["digest"]
        other = drafted(state, "11")

        self.assertCode("PLAN_APPROVAL_STALE", op.approve, other, "2030-01", "sucursal", 2, beto, OPEN, digest)
        self.assertEqual(op.approve(state, "2030-01", "sucursal", 1, beto, OPEN, digest).drafts[("2030-01", "sucursal")].approved_by, "beto")

    def test_pendientes_solo_para_quien_puede_aprobar_y_no_capturo(self):
        self.assertEqual(op.pending_approvals(drafted(plan(), actor=beto), beto), [])
        self.assertCode("PLAN_APPROVER_NOT_CONFIGURED", op.pending_approvals, drafted(plan()), carla)

    def test_reabrir_un_cerrado_exige_la_aprobacion_de_otra_persona(self):
        extended = replace(configuration(2), periods=(replace(JANUARY, end=date(2030, 2, 15)),))
        state = op.reconfigure(plan(), extended, ana, CLOSED)

        self.assertCode("PLAN_NOT_APPROVED", op.reopen_period, state, "2030-01", "motivo demo", ana, CLOSED)
        approved_state = op.approve_reopen(state, "2030-01", "motivo demo", beto, CLOSED)
        self.assertCode("PLAN_NOT_APPROVED", op.reopen_period, approved_state, "2030-01", "motivo demo", beto, CLOSED)
        self.assertCode("PLAN_NOT_APPROVED", op.reopen_period, approved_state, "2030-01", "otro motivo", ana, CLOSED)
        self.assertNotIn("2030-01", op.reopen_period(approved_state, "2030-01", "motivo demo", ana, CLOSED).closed_periods)


if __name__ == "__main__":
    unittest.main()
