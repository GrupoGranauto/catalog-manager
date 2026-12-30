"""Operaciones de historial por vigencia (H-B): orquestacion de `temporal_service` con BigQuery SIMULADO (sin red): alta, cambio efectivo, baja, reingreso, correccion, historial, reintentos (H15),
traduccion de errores del motor y concurrencia SIMULADA (hilos contra una tabla en memoria con la misma semantica optimista). La evidencia contra BigQuery real esta en docs/catalog-vigencia.md (REAL DEV).

    python -m unittest discover -s tests -p "test_temporal_service.py" -v
"""

import threading
import unittest
from datetime import date, datetime, timezone
from unittest import mock

from fastapi import HTTPException
from google.api_core import exceptions as gx

from app.services import catalog_vigencia as vig
from app.services import temporal_service as ts
from app.services import temporal_versions as tv
from app.services.temporal_service import temporal_service

TODAY = date(2026, 11, 11)
E = "ent-1"
SERIALIZATION = "Could not serialize access to table `p.d.t` due to concurrent update"


def f(name, key=False, versioned=False, tipo="STRING", obligatorio=False, **extra):
    return {"campo_id": name.lower(), "nombre_campo": name, "etiqueta": name, "tipo": tipo, "obligatorio": obligatorio, "orden": extra.pop("orden", 1), "activo": True,
            "clave_negocio": key, "versionado": versioned, **extra}


FIELDS = [f("ID", key=True, orden=1, obligatorio=True), f("NOMBRE", orden=2), f("AGENCIA", versioned=True, orden=3), f("GRUPO", versioned=True, orden=4)]


def row(version, desde, hasta=None, **values):
    base = {"registro_id": f"r{version}", tv.COL_ENTITY: E, tv.COL_VERSION: version, tv.COL_FROM: desde, tv.COL_TO: hasta, "ID": "A1", "NOMBRE": "Ana", "AGENCIA": "Hermosillo", "GRUPO": "G1"}
    base.update(values)

    return base


class Job:
    def __init__(self, rows=(), affected=1, action=None):
        self.rows, self.num_dml_affected_rows, self.action = list(rows), affected, action

    def result(self):
        if self.action is not None:
            self.action()

        return self.rows


class Base(unittest.TestCase):
    """Harness: contexto fijo, versiones en memoria y registro de lo que se ejecuta."""

    def setUp(self):
        self.rows = [row(1, date(2026, 1, 1), date(2026, 3, 15)), row(2, date(2026, 3, 15), AGENCIA="Nogales")]
        self.key_rows = []
        self.executed = []
        self.affected = 1
        self.script_error = None
        normal = list(FIELDS)
        ctx = {"catalog": {"catalogo_id": "cat1", "organizacion_id": "org", "modo_vigencia": "historico"}, "fields": normal, "normal": normal, "table": "`p.d.t`",
               "keys": [x for x in normal if x["clave_negocio"]], "versioned": [x for x in normal if x["versionado"]]}
        self.ctx = ctx

        def query(_ctx, sql, params, write=False):
            self.executed.append((sql, {p.name: p.value for p in params}, write))

            if sql.lstrip().startswith("SELECT DISTINCT"):
                return Job(self.key_rows)

            if "WHERE `registro_id`" in sql:
                wanted = {p.name: p.value for p in params}["registro_id"]

                return Job([r for r in self.rows if r["registro_id"] == wanted])

            if "BEGIN TRANSACTION" in sql and self.script_error is not None:
                def fail():
                    raise self.script_error

                return Job(action=fail)

            return Job(affected=self.affected)

        for patcher in (
            mock.patch.object(temporal_service, "context", lambda catalog_id: self.ctx),
            mock.patch.object(temporal_service, "read_versions", lambda ctx, entity: [dict(r) for r in self.rows if r[tv.COL_ENTITY] == entity]),
            mock.patch.object(temporal_service, "_query", query),
            mock.patch.object(ts, "today", lambda now=None: TODAY),
            mock.patch.object(ts.time, "sleep", lambda seconds: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def reject(self, func, *args, **kwargs):
        with self.assertRaises(HTTPException) as caught:
            func(*args, **kwargs)

        return caught.exception

    def code(self, func, *args, **kwargs):
        error = self.reject(func, *args, **kwargs)

        return error.detail["code"]


class Dates(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(ts.parse_date("2026-03-15", "x"), date(2026, 3, 15))
        self.assertEqual(ts.parse_date(date(2026, 3, 15), "x"), date(2026, 3, 15))

        for bad in (None, "", "15/03/2026", "2026-3-15", "2026-03-15T00:00:00", "2026-13-01", 20260315, datetime(2026, 3, 15)):
            with self.subTest(bad=bad):
                self.assertEqual(self.get(bad), vig.TEMPORAL_INPUT_INVALID)

    @staticmethod
    def get(value):
        try:
            ts.parse_date(value, "x")
        except vig.TemporalRejection as error:
            return error.code

    def test_expected_version(self):
        self.assertEqual(ts.parse_expected_version(3), 3)

        for bad in (None, 0, -1, "1", 1.0, True):
            with self.assertRaises(vig.TemporalRejection):
                ts.parse_expected_version(bad)

    def test_hoy_es_la_fecha_de_hermosillo_utc_menos_7(self):
        self.assertEqual(ts.today(datetime(2026, 11, 12, 5, 0, tzinfo=timezone.utc)), date(2026, 11, 11))      # 22:00 del 11 en Hermosillo
        self.assertEqual(ts.today(datetime(2026, 11, 12, 7, 0, tzinfo=timezone.utc)), date(2026, 11, 12))      # 00:00 del 12
        self.assertEqual(ts.today(datetime(2026, 11, 12, 6, 59, tzinfo=timezone.utc)), date(2026, 11, 11))


class Retry(unittest.TestCase):
    """H15: solo serializacion; maximo 3 intentos totales; backoff corto con jitter; sin esperar indefinidamente."""

    def run_op(self, errors, **kwargs):
        calls, sleeps = [], []
        queue = list(errors)

        def operation():
            calls.append(1)
            error = queue.pop(0) if queue else None

            if error is not None:
                raise error

            return "ok"

        result = ts.run_with_retry(operation, sleep=sleeps.append, jitter=lambda a, b: 1.0, **kwargs)

        return result, len(calls), sleeps

    def test_sin_error_no_hay_reintentos(self):
        self.assertEqual(self.run_op([]), ("ok", 1, []))

    def test_serializacion_se_reintenta_con_backoff_creciente_y_jitter(self):
        result, calls, sleeps = self.run_op([gx.BadRequest(SERIALIZATION), gx.BadRequest(SERIALIZATION)])

        self.assertEqual((result, calls), ("ok", 3))
        self.assertEqual(sleeps, [ts.BACKOFF_BASE_SECONDS * 1, ts.BACKOFF_BASE_SECONDS * 2])
        self.assertLess(sum(sleeps), 2, "espera corta")

    def test_maximo_3_intentos_totales_y_error_estable_de_concurrencia(self):
        errors = [gx.BadRequest(SERIALIZATION)] * 5
        calls = []

        def operation():
            calls.append(1)
            raise errors.pop()

        with self.assertRaises(vig.TemporalRejection) as caught:
            ts.run_with_retry(operation, sleep=lambda s: None, jitter=lambda a, b: 1.0)

        self.assertEqual(len(calls), 3)
        self.assertEqual((caught.exception.code, caught.exception.status_code), (vig.TEMPORAL_SERIALIZATION_CONFLICT, 409))
        self.assertEqual(ts.MAX_ATTEMPTS, 3)

    def test_conflictos_funcionales_nunca_se_reintentan(self):
        for message in ("VIGENCIA_CONFLICT", "OPEN_COUNT", "EMPTY_RANGE", "OVERLAP", "ENTITY_EXISTS", "VERSION_DUPLICATE"):
            with self.subTest(message=message), self.assertRaises(gx.BadRequest):
                result, calls, _ = self.run_op([gx.BadRequest(f"assertion failed {message}")])

        # una sola llamada
        calls = []

        def operation():
            calls.append(1)
            raise gx.BadRequest("assertion failed VIGENCIA_CONFLICT")

        with self.assertRaises(gx.BadRequest):
            ts.run_with_retry(operation, sleep=lambda s: None)

        self.assertEqual(len(calls), 1)

    def test_otros_errores_y_errores_de_policy_no_se_reintentan(self):
        for error in (gx.BadRequest("Quota exceeded"), gx.Forbidden("sin permiso"), gx.NotFound("x")):
            calls = []

            def operation(error=error):
                calls.append(1)
                raise error

            with self.subTest(error=type(error).__name__), self.assertRaises(type(error)):
                ts.run_with_retry(operation, sleep=lambda s: None)

            self.assertEqual(len(calls), 1)

        calls = []

        def policy():
            calls.append(1)
            raise vig.TemporalRejection(vig.TEMPORAL_VERSION_CONFLICT)

        with self.assertRaises(vig.TemporalRejection):
            ts.run_with_retry(policy, sleep=lambda s: None)

        self.assertEqual(len(calls), 1)

    def test_errores_que_no_son_de_bigquery_se_propagan(self):
        with self.assertRaises(ValueError):
            ts.run_with_retry(lambda: (_ for _ in ()).throw(ValueError("x")), sleep=lambda s: None)


class Translate(unittest.TestCase):
    def test_asserts_a_codigos_estables(self):
        cases = {
            "VIGENCIA_CONFLICT": vig.TEMPORAL_VERSION_CONFLICT, "VERSION_DUPLICATE": vig.TEMPORAL_VERSION_CONFLICT, "ENTITY_EXISTS": vig.TEMPORAL_ENTITY_EXISTS,
            "OPEN_COUNT": vig.TEMPORAL_INVARIANT_VIOLATION, "EMPTY_RANGE": vig.TEMPORAL_INVARIANT_VIOLATION, "OVERLAP": vig.TEMPORAL_INVARIANT_VIOLATION,
        }

        for name, code in cases.items():
            error = ts.translate_engine_error(gx.BadRequest(f"Assertion failed: {name}"))
            self.assertEqual(error.code, code, name)

        self.assertEqual(ts.translate_engine_error(gx.BadRequest("assertion OVERLAP")).reason, "OVERLAP")

    def test_otros_errores_pasan_igual(self):
        for error in (gx.BadRequest("Quota"), RuntimeError("x"), gx.BadRequest(SERIALIZATION)):
            self.assertIs(ts.translate_engine_error(error), error)

    def test_motivos_del_modulo_puro_a_codigos(self):
        mapping = {
            tv.REJECT_STALE_VERSION: vig.TEMPORAL_VERSION_CONFLICT, tv.REJECT_NO_OPEN_VERSION: vig.TEMPORAL_ALREADY_CLOSED, tv.REJECT_ALREADY_OPEN: vig.TEMPORAL_ALREADY_OPEN,
            tv.REJECT_EFFECTIVE_NOT_AFTER_START: vig.TEMPORAL_INVALID_EFFECTIVE_DATE, tv.REJECT_HISTORY_INSERT_NOT_SUPPORTED: vig.TEMPORAL_INVALID_EFFECTIVE_DATE,
            tv.REJECT_BAJA_BEFORE_START: vig.TEMPORAL_INVALID_EFFECTIVE_DATE, tv.REJECT_REACTIVATION_OVERLAPS: vig.TEMPORAL_INVALID_EFFECTIVE_DATE,
            tv.REJECT_EMPTY_ENTITY: vig.TEMPORAL_ENTITY_NOT_FOUND, tv.REJECT_BUSINESS_KEY_EMPTY: vig.TEMPORAL_INPUT_INVALID,
        }

        for reason, code in mapping.items():
            self.assertEqual(ts.rejection_for(tv.Rejection(reason)).code, code, reason)

        self.assertEqual(ts.rejection_for(tv.Rejection("desconocido")).code, vig.TEMPORAL_INVARIANT_VIOLATION)


class Create(Base):
    VALUES = {"ID": "B7", "NOMBRE": "Beto", "AGENCIA": "Nogales", "GRUPO": "G2"}

    def test_alta_version_1_abierta_con_uuid_y_fecha_por_omision_hoy(self):
        result = temporal_service.create_entity("cat1", dict(self.VALUES), "u1")

        self.assertEqual((result["version"], result["vigencia_desde"]), (1, "2026-11-11"))
        self.assertTrue(result["entidad_id"])
        sql, params, write = self.executed[-1]
        self.assertTrue(write)
        self.assertIn("INSERT INTO", sql)
        self.assertEqual((params["entidad_id"], params["effective_date"], params["usuario"], params["catalogo_id"]), (result["entidad_id"], date(2026, 11, 11), "u1", "cat1"))
        self.assertIn("key_0", params)
        self.assertEqual(params["key_0"], "B7")

    def test_fecha_efectiva_explicita(self):
        self.assertEqual(temporal_service.create_entity("cat1", dict(self.VALUES), "u1", "2026-01-01")["vigencia_desde"], "2026-01-01")

    def test_entidad_distinta_por_alta_y_registro_distinto(self):
        first = temporal_service.create_entity("cat1", dict(self.VALUES), "u1")
        second = temporal_service.create_entity("cat1", dict(self.VALUES, ID="B8"), "u1")

        self.assertNotEqual(first["entidad_id"], second["entidad_id"])

    def test_clave_existente_se_rechaza_antes_de_escribir(self):
        self.key_rows = [{"entidad_id": "otra"}]

        self.assertEqual(self.code(temporal_service.create_entity, "cat1", dict(self.VALUES), "u1"), vig.TEMPORAL_ENTITY_EXISTS)
        self.assertFalse([e for e in self.executed if "INSERT INTO" in e[0]])

    def test_clave_vacia_o_ausente(self):
        for values in ({"NOMBRE": "x"}, {"ID": "", "NOMBRE": "x"}, {"ID": None}):
            error = self.reject(temporal_service.create_entity, "cat1", dict(values), "u1")
            self.assertEqual(error.status_code, 400)

    def test_obligatorios_y_campos_desconocidos(self):
        self.assertEqual(self.reject(temporal_service.create_entity, "cat1", {"NOMBRE": "x"}, "u1").status_code, 400)
        self.assertEqual(self.reject(temporal_service.create_entity, "cat1", dict(self.VALUES, ZZ="1"), "u1").status_code, 400)

    def test_las_columnas_de_vigencia_no_se_envian(self):
        for name in tv.TECHNICAL_COLUMNS:
            self.assertEqual(self.code(temporal_service.create_entity, "cat1", dict(self.VALUES, **{name: 1}), "u1"), vig.TEMPORAL_INPUT_INVALID)

    def test_fecha_invalida(self):
        self.assertEqual(self.code(temporal_service.create_entity, "cat1", dict(self.VALUES), "u1", "mañana"), vig.TEMPORAL_INPUT_INVALID)

    def test_un_error_de_assert_se_traduce(self):
        self.script_error = gx.BadRequest("assertion failed ENTITY_EXISTS")
        self.assertEqual(self.code(temporal_service.create_entity, "cat1", dict(self.VALUES), "u1"), vig.TEMPORAL_ENTITY_EXISTS)


class Change(Base):
    def change(self, values, effective="2026-06-01", expected=2, user="u1", entity=E):
        return temporal_service.change("cat1", entity, values, effective, expected, user)

    def test_cambio_efectivo_cierra_la_abierta_e_inserta_la_siguiente_con_los_valores_vigentes(self):
        result = self.change({"AGENCIA": "Cancun"})

        self.assertEqual((result["version"], result["vigencia_desde"], result["changed_fields"]), (3, "2026-06-01", ["AGENCIA"]))
        sql, params, _ = self.executed[-1]
        self.assertIn("BEGIN TRANSACTION", sql)
        self.assertIn("ASSERT n = 1 AS 'VIGENCIA_CONFLICT'", sql)
        self.assertEqual((params["expected_version"], params["effective_date"], params["entidad_id"]), (2, date(2026, 6, 1), E))
        values = {k: v for k, v in params.items() if k.startswith("field_")}
        self.assertEqual(sorted(values.values()), sorted(["A1", "Ana", "Cancun", "G1"]), "valores vigentes + el cambio")

    def test_cambio_futuro_y_pasado_controlado(self):
        self.assertEqual(self.change({"AGENCIA": "X"}, "2027-01-01")["version"], 3)
        self.assertEqual(self.change({"AGENCIA": "X"}, "2026-03-16")["version"], 3)

    def test_expected_obsoleto_es_409_funcional_sin_ejecutar_nada(self):
        error = self.reject(self.change, {"AGENCIA": "X"}, "2026-06-01", 1)

        self.assertEqual((error.detail["code"], error.status_code), (vig.TEMPORAL_VERSION_CONFLICT, 409))
        self.assertEqual(self.executed, [])

    def test_fecha_efectiva_invalida(self):
        for effective in ("2026-03-15", "2026-01-01", "2026-02-01"):
            self.assertEqual(self.code(self.change, {"AGENCIA": "X"}, effective), vig.TEMPORAL_INVALID_EFFECTIVE_DATE, effective)

        self.assertEqual(self.executed, [])

    def test_solo_campos_versionados(self):
        error = self.reject(self.change, {"NOMBRE": "Ana M"})
        self.assertEqual((error.detail["code"], error.detail.get("reason")), (vig.TEMPORAL_INPUT_INVALID, tv.REJECT_NO_CHANGES))
        self.assertEqual(self.code(self.change, {"AGENCIA": "Nogales"}), vig.TEMPORAL_INPUT_INVALID, "sin cambio real")
        self.assertEqual(self.code(self.change, {}), vig.TEMPORAL_INPUT_INVALID)

    def test_la_clave_no_cambia(self):
        self.assertEqual(self.code(self.change, {"ID": "Z9", "AGENCIA": "X"}), vig.TEMPORAL_KEY_CHANGE_NOT_ALLOWED)

    def test_entidad_inexistente_o_dada_de_baja(self):
        self.assertEqual(self.code(self.change, {"AGENCIA": "X"}, entity="no-existe"), vig.TEMPORAL_ENTITY_NOT_FOUND)
        self.rows[-1][tv.COL_TO] = date(2026, 9, 1)
        self.assertEqual(self.code(self.change, {"AGENCIA": "X"}), vig.TEMPORAL_ALREADY_CLOSED)

    def test_serializacion_agotada_y_conflicto_del_motor(self):
        self.script_error = gx.BadRequest("assertion failed VIGENCIA_CONFLICT")
        self.assertEqual(self.code(self.change, {"AGENCIA": "X"}), vig.TEMPORAL_VERSION_CONFLICT)

    def test_calculados_imagenes_y_valores_invalidos(self):
        self.ctx["fields"].append(f("CALC", calculado=True, calculo={"op": "X"}, orden=9))
        self.assertEqual(self.reject(self.change, {"CALC": "x"}).status_code, 400)
        self.assertEqual(self.reject(self.change, {"ZZ": "x"}).status_code, 400)
        self.assertEqual(self.reject(self.change, {"AGENCIA": "x" * 200}).status_code, 400, "limite de 120 caracteres")


class Close(Base):
    def test_baja_inclusiva_guarda_hasta_mas_un_dia(self):
        result = temporal_service.close("cat1", E, "2026-06-30", 2, "u1")

        self.assertEqual((result["fecha_baja"], result["vigencia_hasta"], result["version"]), ("2026-06-30", "2026-07-01", 2))
        sql, params, write = self.executed[-1]
        self.assertTrue(write and sql.lstrip().startswith("UPDATE"))
        self.assertEqual((params["hasta_date"], params["expected_version"]), (date(2026, 7, 1), 2))

    def test_la_baja_visible_14_mar_se_guarda_como_15_mar(self):
        self.rows[-1][tv.COL_FROM] = date(2026, 3, 1)
        self.assertEqual(temporal_service.close("cat1", E, "2026-03-14", 2, "u1")["vigencia_hasta"], "2026-03-15")

    def test_conflicto_si_no_se_afecta_exactamente_una_fila(self):
        self.affected = 0
        self.assertEqual(self.code(temporal_service.close, "cat1", E, "2026-06-30", 2, "u1"), vig.TEMPORAL_VERSION_CONFLICT)

    def test_rechazos_previos_no_ejecutan_nada(self):
        self.assertEqual(self.code(temporal_service.close, "cat1", E, "2026-06-30", 1, "u1"), vig.TEMPORAL_VERSION_CONFLICT)
        self.assertEqual(self.code(temporal_service.close, "cat1", E, "2026-03-10", 2, "u1"), vig.TEMPORAL_INVALID_EFFECTIVE_DATE)
        self.assertEqual(self.code(temporal_service.close, "cat1", E, "ayer", 2, "u1"), vig.TEMPORAL_INPUT_INVALID)
        self.assertEqual(self.code(temporal_service.close, "cat1", "no", "2026-06-30", 2, "u1"), vig.TEMPORAL_ENTITY_NOT_FOUND)
        self.assertEqual(self.executed, [])

    def test_doble_baja(self):
        self.rows[-1][tv.COL_TO] = date(2026, 9, 1)
        self.assertEqual(self.code(temporal_service.close, "cat1", E, "2026-12-30", 2, "u1"), vig.TEMPORAL_ALREADY_CLOSED)


class Reactivate(Base):
    def setUp(self):
        super().setUp()
        self.rows[-1][tv.COL_TO] = date(2026, 7, 1)

    def test_reingreso_misma_entidad_version_siguiente_con_hueco(self):
        result = temporal_service.reactivate("cat1", E, "2026-09-01", 2, "u1")

        self.assertEqual((result["entidad_id"], result["version"], result["vigencia_desde"]), (E, 3, "2026-09-01"))
        sql, params, _ = self.executed[-1]
        self.assertEqual((params["new_version"], params["expected_version"], params["entidad_id"]), (3, 2, E))
        self.assertEqual(sorted(v for k, v in params.items() if k.startswith("field_")), sorted(["A1", "Ana", "Nogales", "G1"]), "hereda los valores de la ultima version")

    def test_valores_nuevos_en_el_reingreso(self):
        temporal_service.reactivate("cat1", E, "2026-09-01", 2, "u1", {"GRUPO": "G9"})
        self.assertIn("G9", [v for k, v in self.executed[-1][1].items() if k.startswith("field_")])

    def test_rechazos(self):
        self.assertEqual(self.code(temporal_service.reactivate, "cat1", E, "2026-09-01", 1, "u1"), vig.TEMPORAL_VERSION_CONFLICT)
        self.assertEqual(self.code(temporal_service.reactivate, "cat1", E, "2026-06-30", 2, "u1"), vig.TEMPORAL_INVALID_EFFECTIVE_DATE)
        self.assertEqual(self.code(temporal_service.reactivate, "cat1", E, "2026-09-01", 2, "u1", {"ID": "Z"}), vig.TEMPORAL_KEY_CHANGE_NOT_ALLOWED)
        self.rows[-1][tv.COL_TO] = None
        self.assertEqual(self.code(temporal_service.reactivate, "cat1", E, "2026-09-01", 2, "u1"), vig.TEMPORAL_ALREADY_OPEN)
        self.assertFalse([e for e in self.executed if "INSERT" in e[0]])


class Correction(Base):
    def test_campo_no_versionado_es_correccion_en_sitio_y_no_crea_version(self):
        with mock.patch.object(ts.catalog_service, "update_record", return_value={"status": "ok"}) as update:
            result = temporal_service.correct("cat1", "r2", {"NOMBRE": "Ana M"}, "u1")

        update.assert_called_once()
        self.assertTrue(update.call_args.kwargs["_temporal"])
        self.assertEqual((result["changed_fields"], result["version"], result["entidad_id"]), (["NOMBRE"], 2, E))
        self.assertFalse([e for e in self.executed if "INSERT" in e[0]])

    def test_campo_versionado_exige_nueva_vigencia(self):
        self.assertEqual(self.code(temporal_service.classify_correction, "cat1", "r2", {"AGENCIA": "Otra"}), vig.TEMPORAL_VERSION_REQUIRED)

    def test_la_clave_no_se_corrige(self):
        self.assertEqual(self.code(temporal_service.classify_correction, "cat1", "r2", {"ID": "Z"}), vig.TEMPORAL_KEY_CHANGE_NOT_ALLOWED)

    def test_registro_inexistente(self):
        self.assertEqual(self.code(temporal_service.classify_correction, "cat1", "no", {"NOMBRE": "x"}), vig.TEMPORAL_ENTITY_NOT_FOUND)

    def test_version_cerrada_vs_vigente(self):
        self.assertTrue(temporal_service.classify_correction("cat1", "r1", {"NOMBRE": "x"})["closed"], "v1 ya no esta en vigor")
        self.assertFalse(temporal_service.classify_correction("cat1", "r2", {"NOMBRE": "x"})["closed"], "version abierta")
        self.rows[-1][tv.COL_TO] = date(2027, 1, 1)      # cambio programado: sigue en vigor hoy
        self.assertFalse(temporal_service.classify_correction("cat1", "r2", {"NOMBRE": "x"})["closed"])
        self.rows[-1][tv.COL_TO] = date(2026, 11, 11)    # hasta == hoy: ya no esta en vigor
        self.assertTrue(temporal_service.classify_correction("cat1", "r2", {"NOMBRE": "x"})["closed"])

    def test_sin_cambios_no_escribe(self):
        with mock.patch.object(ts.catalog_service, "update_record") as update:
            result = temporal_service.correct("cat1", "r2", {"NOMBRE": "Ana"}, "u1")

        update.assert_not_called()
        self.assertEqual(result["changed_fields"], [])


class History(Base):
    def test_versiones_ordenadas_con_baja_visible_y_banderas(self):
        self.rows.append(row(3, date(2027, 1, 1), AGENCIA="Cancun"))
        self.rows[1][tv.COL_TO] = date(2027, 1, 1)
        result = temporal_service.history("cat1", E)

        self.assertTrue(result["consistente"])
        self.assertEqual([v["version"] for v in result["versiones"]], [1, 2, 3])
        first, second, third = result["versiones"]
        self.assertEqual((first["vigencia_hasta"], first["fecha_baja"], first["vigente"], first["futura"]), ("2026-03-15", "2026-03-14", False, False))
        self.assertEqual((second["vigente"], second["futura"], second["fecha_baja"]), (True, False, "2026-12-31"))
        self.assertEqual((third["vigente"], third["futura"], third["vigencia_hasta"], third["fecha_baja"]), (False, True, None, None))
        self.assertEqual(set(third["valores"]), {"ID", "NOMBRE", "AGENCIA", "GRUPO"}, "sin columnas tecnicas irrelevantes")
        self.assertEqual(third["registro_id"], "r3")

    def test_historial_inconsistente_se_senala(self):
        self.rows.append(row(3, date(2026, 1, 1)))
        self.assertFalse(temporal_service.history("cat1", E)["consistente"])

    def test_entidad_inexistente(self):
        self.assertEqual(self.code(temporal_service.history, "cat1", "no"), vig.TEMPORAL_ENTITY_NOT_FOUND)


class MemoryTable:
    """Tabla en memoria con la semantica optimista de la transaccion: cerrar la abierta SOLO si sigue siendo `expected` (atomico bajo un cerrojo); si no, el `ASSERT` falla. Permite inyectar errores
    de serializacion del motor."""

    def __init__(self, entities, serialization_failures=0):
        self.lock = threading.Lock()
        self.rows = {e: [dict(row(1, date(2026, 1, 1)), **{tv.COL_ENTITY: e})] for e in entities}
        self.serialization_failures = serialization_failures
        self.attempts = 0

    def query(self, ctx, sql, params, write=False):
        return Job(action=lambda: self.script(sql, params))

    def script(self, sql, params):
        p = {x.name: x.value for x in params}

        with self.lock:
            self.attempts += 1

            if self.serialization_failures > 0:
                self.serialization_failures -= 1
                raise gx.BadRequest(SERIALIZATION)

            versions = self.rows[p["entidad_id"]]
            current = next((r for r in versions if r[tv.COL_TO] is None), None)

            if current is None or current[tv.COL_VERSION] != p["expected_version"] or current[tv.COL_FROM] >= p["effective_date"]:
                raise gx.BadRequest("assertion failed VIGENCIA_CONFLICT")

            current[tv.COL_TO] = p["effective_date"]
            versions.append(dict(row(p["expected_version"] + 1, p["effective_date"]), **{tv.COL_ENTITY: p["entidad_id"]}))


class SimulatedConcurrency(Base):
    """SIMULATED: hilos reales contra una tabla en memoria con la misma semantica; valida la orquestacion (expected_version, sin reintento de conflictos, reintento de serializacion)."""

    def attach(self, table):
        for patcher in (
            mock.patch.object(temporal_service, "read_versions", lambda ctx, entity: [dict(r) for r in table.rows[entity]]),
            mock.patch.object(temporal_service, "_query", table.query),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def race(self, calls):
        results, barrier = [], threading.Barrier(len(calls))

        def run(func):
            barrier.wait()

            try:
                results.append(("ok", func()))
            except HTTPException as error:
                results.append((error.detail["code"], None))

        threads = [threading.Thread(target=run, args=(c,)) for c in calls]
        [t.start() for t in threads]
        [t.join() for t in threads]

        return results

    def test_misma_entidad_solo_un_cambio_valido_y_los_demas_409_funcional_sin_reintento(self):
        table = MemoryTable([E])
        self.attach(table)
        calls = [lambda i=i: temporal_service.change("cat1", E, {"AGENCIA": f"Z{i}"}, f"2026-06-{10 + i:02d}", 1, "u") for i in range(8)]
        results = self.race(calls)

        self.assertEqual(sum(1 for r, _ in results if r == "ok"), 1)
        self.assertEqual({r for r, _ in results} - {"ok"}, {vig.TEMPORAL_VERSION_CONFLICT})
        self.assertEqual(tv.validate_versions(self.versions(table, E)), [])
        self.assertEqual(len(table.rows[E]), 2)
        self.assertEqual(table.attempts, 1, "los conflictos funcionales se rechazan por expected_version antes de ejecutar: no hay reintentos")

    def test_entidades_distintas_todas_progresan(self):
        entities = [f"e{i}" for i in range(6)]
        table = MemoryTable(entities)
        self.attach(table)
        results = self.race([lambda e=e: temporal_service.change("cat1", e, {"AGENCIA": "N"}, "2026-06-01", 1, "u") for e in entities])

        self.assertEqual([r for r, _ in results], ["ok"] * 6)

        for entity in entities:
            self.assertEqual(tv.validate_versions(self.versions(table, entity)), [])

    @staticmethod
    def versions(table, entity):
        return [tv.Version(entity, r[tv.COL_VERSION], r[tv.COL_FROM], r[tv.COL_TO]) for r in table.rows[entity]]


class RetryInsideOperations(Base):
    """Con el helper REAL: la serializacion transitoria se reintenta dentro de la operacion y el conflicto funcional no."""

    def make(self, failures):
        table = MemoryTable([E], serialization_failures=failures)

        for patcher in (
            mock.patch.object(temporal_service, "read_versions", lambda ctx, entity: [dict(r) for r in table.rows[entity]]),
            mock.patch.object(temporal_service, "_query", table.query),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        return table

    def test_dos_serializaciones_transitorias_y_progreso(self):
        table = self.make(2)
        result = temporal_service.change("cat1", E, {"AGENCIA": "N"}, "2026-06-01", 1, "u")

        self.assertEqual(result["version"], 2)
        self.assertEqual(table.attempts, 3)

    def test_tres_serializaciones_agotan_el_presupuesto(self):
        table = self.make(5)

        with self.assertRaises(HTTPException) as caught:
            temporal_service.change("cat1", E, {"AGENCIA": "N"}, "2026-06-01", 1, "u")

        self.assertEqual(caught.exception.detail["code"], vig.TEMPORAL_SERIALIZATION_CONFLICT)
        self.assertEqual(table.attempts, 3)
        self.assertEqual(len(table.rows[E]), 1, "no se aplico nada")

    def test_un_conflicto_funcional_no_consume_reintentos(self):
        table = self.make(0)

        with self.assertRaises(HTTPException) as caught:
            temporal_service.change("cat1", E, {"AGENCIA": "N"}, "2026-06-01", 7, "u")

        self.assertEqual(caught.exception.detail["code"], vig.TEMPORAL_VERSION_CONFLICT)
        self.assertEqual(table.attempts, 0, "el expected obsoleto se rechaza antes de ejecutar")

    def test_conflicto_del_motor_se_traduce_y_no_se_reintenta(self):
        table = self.make(0)
        table.rows[E][0][tv.COL_VERSION] = 1
        original = table.script

        def stale(sql, params):
            table.attempts += 1
            raise gx.BadRequest("assertion failed VIGENCIA_CONFLICT")

        table.script = stale

        with self.assertRaises(HTTPException) as caught:
            temporal_service.change("cat1", E, {"AGENCIA": "N"}, "2026-06-01", 1, "u")

        self.assertEqual(caught.exception.detail["code"], vig.TEMPORAL_VERSION_CONFLICT)
        self.assertEqual(table.attempts, 1)
        self.assertIsNotNone(original)

    def test_entidades_distintas_con_serializaciones_progresan(self):
        entities = [f"e{i}" for i in range(3)]
        table = MemoryTable(entities, serialization_failures=2)

        for patcher in (
            mock.patch.object(temporal_service, "read_versions", lambda ctx, entity: [dict(r) for r in table.rows[entity]]),
            mock.patch.object(temporal_service, "_query", table.query),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        for entity in entities:
            self.assertEqual(temporal_service.change("cat1", entity, {"AGENCIA": "N"}, "2026-06-01", 1, "u")["version"], 2)


if __name__ == "__main__":
    unittest.main()
