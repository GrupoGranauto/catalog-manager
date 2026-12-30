"""PHASE-4A / E1: observacion de campos obligatorios. SOLO observa: no rechaza nada nuevo, no relaja nada y no registra valores. Datos sinteticos, BigQuery SIMULADO.

    python -m unittest discover -s tests -p "test_required_observation.py" -v
"""

import contextlib
import decimal
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from test_import_records import FakeClient, field, make_csv

from app.config import Settings, settings
from app.services import required_observation as obs
from app.services.catalog_import_service import catalog_import_service, match_columns, parse_file
from app.services.catalog_service import catalog_service
from app.services.temporal_service import temporal_service
from test_temporal_import import Base as TemporalImportBase, field as import_field
from test_temporal_service import E, TODAY, Base as TemporalBase, row

LOGGER = "app.required_fields"
SENTINEL = "SENSIBLE-ZZ9"
USER = "persona-sintetica@example.test"
OTHER_SENTINEL = "OTRA-VARIABLE-QX7"
BACKEND = Path(__file__).resolve().parents[1]


def observation(value):
    """Fija el modo del interruptor durante un bloque."""

    return mock.patch.object(settings, "required_field_observation", value)


_MODE = observation("observe")


def setUpModule():
    # Las pruebas de deteccion y paridad de este archivo corren con el observador ENCENDIDO (por defecto esta apagado).
    _MODE.start()


def tearDownModule():
    _MODE.stop()


def f(name, tipo="STRING", obligatorio=True, **extra):
    return {**field(name, tipo, obligatorio), "campo_id": f"id-{name}", **extra}


class Capture:
    """Eventos emitidos por el observador (payload JSON ya decodificado)."""

    def __init__(self, test):
        self.test, self.lines = test, []

    @contextlib.contextmanager
    def __call__(self):
        with mock.patch.object(obs.logger, "info", side_effect=lambda template, payload: self.lines.append(template % payload)):
            yield self

    @property
    def events(self):
        return [json.loads(line.split(" ", 1)[1]) for line in self.lines]

    def violations(self):
        return sorted((v["field_id"], v["kind"], v["state"], v["effect"], v["count"]) for e in self.events for v in e["violations"])


class BlankKindTests(unittest.TestCase):
    def test_vacios(self):
        for value, kind in [(None, "null"), ("", "empty"), (" ", "whitespace"), ("\t\n  ", "whitespace")]:
            self.assertEqual(obs.blank_kind(value), kind, repr(value))

    def test_valores_validos_incluidos_cero_y_false(self):
        for value in [0, 0.0, False, True, decimal.Decimal("0"), "0", "false", "False", " a ", date(2026, 1, 1)]:
            self.assertIsNone(obs.blank_kind(value), repr(value))

    def test_solo_campos_obligatorios_capturables(self):
        fields = [f("A"), f("B", obligatorio=False), f("C", calculado=True), f("D", activo=False)]

        self.assertEqual([x["nombre_campo"] for x in obs.required_fields(fields)], ["A"])


class ClassificationTests(unittest.TestCase):
    fields = [f("TEXTO"), f("NUMERO", "INT64"), f("BANDERA", "BOOL"), f("FOTO", "IMAGEN")]

    def observe(self, call):
        capture = Capture(self)

        with capture():
            call()

        return capture

    def test_alta_distingue_omitido_y_enviado_y_efecto(self):
        capture = self.observe(lambda: obs.observe_create("record_create", "cat-1", self.fields, {"TEXTO": "   ", "NUMERO": 0, "BANDERA": False}))
        self.assertEqual(capture.violations(), [("id-FOTO", "missing", "omitted", "already_rejected", 1), ("id-TEXTO", "whitespace", "sent", "would_reject", 1)])

        capture = self.observe(lambda: obs.observe_create("record_create", "cat-1", self.fields, {"TEXTO": "", "NUMERO": None, "BANDERA": " ", "FOTO": "a.jpg"}))
        self.assertEqual(capture.violations(), [
            ("id-BANDERA", "whitespace", "sent", "would_reject", 1),
            ("id-NUMERO", "null", "sent", "already_rejected", 1),
            ("id-TEXTO", "empty", "sent", "would_reject", 1),
        ])

    def test_edicion_distingue_modificado_y_existente(self):
        current = {"TEXTO": "antes", "NUMERO": None, "BANDERA": False, "FOTO": ""}
        capture = self.observe(lambda: obs.observe_update("record_update", "cat-1", self.fields, {"TEXTO": None, "NUMERO": ""}, current))

        self.assertEqual(capture.violations(), [
            ("id-FOTO", "empty", "existing", "legacy", 1),            # no enviado y ya estaba vacio
            ("id-NUMERO", "empty", "existing", "legacy", 1),          # enviado, pero ya estaba vacio: no es un incumplimiento nuevo
            ("id-TEXTO", "null", "modified", "would_reject", 1),      # vaciar un obligatorio
        ])

    def test_edicion_sin_registro_actual_trata_lo_enviado_como_modificado(self):
        capture = self.observe(lambda: obs.observe_update("record_update", "cat-1", self.fields, {"TEXTO": " "}, None))

        self.assertEqual(capture.violations(), [("id-TEXTO", "whitespace", "modified", "would_reject", 1)])

    def test_sin_incumplimientos_no_emite(self):
        values = {"TEXTO": "x", "NUMERO": 0, "BANDERA": False, "FOTO": "a.jpg"}

        self.assertEqual(self.observe(lambda: obs.observe_create("record_create", "cat-1", self.fields, values)).lines, [])
        self.assertEqual(self.observe(lambda: obs.observe_update("record_update", "cat-1", self.fields, {"NUMERO": 0}, values)).lines, [])

    def test_no_registra_valores_nombres_ni_identificadores_no_validos(self):
        fields = [f("CURP_SECRETA", campo_id="campo-001"), f("RARO", campo_id=f"x {SENTINEL}\ninyectado", tipo=f"STRING {SENTINEL}")]
        data = {"CURP_SECRETA": " ", "RARO": "", "OTRO": SENTINEL}
        current = {"CURP_SECRETA": SENTINEL, "RARO": SENTINEL, "OTRO": SENTINEL}
        capture = self.observe(lambda: obs.observe_update("record_update", f"cat {SENTINEL}", fields, data, current))
        text = "\n".join(capture.lines)

        self.assertTrue(capture.lines)
        for secret in (SENTINEL, "CURP_SECRETA", "RARO", "inyectado"):
            self.assertNotIn(secret, text)
        self.assertEqual(set(capture.events[0]), {"mode", "operation", "catalog_id", "violations", "total_violations", "total_entries", "omitted_entries", "truncated"})
        self.assertEqual(set(capture.events[0]["violations"][0]), {"field_id", "type", "kind", "state", "effect", "count"})
        self.assertEqual(capture.events[0]["mode"], "observe")

    def test_no_modifica_los_datos_y_un_fallo_interno_no_se_propaga(self):
        data, current = {"TEXTO": "  "}, {"TEXTO": "x"}
        obs.observe_update("record_update", "cat-1", self.fields, data, current)
        self.assertEqual((data, current), ({"TEXTO": "  "}, {"TEXTO": "x"}))

        with mock.patch.object(obs.logger, "info", side_effect=RuntimeError(SENTINEL)), self.assertLogs(LOGGER, "WARNING") as logs:
            obs.observe_create("record_create", "cat-1", self.fields, {})

        self.assertNotIn(SENTINEL, "\n".join(logs.output))
        obs.observe_create("record_create", "cat-1", None, None)          # entradas absurdas: nunca lanza
        obs.observe_update("record_update", "cat-1", [None], 5, 7)
        obs.observe_rows("import_insert", "cat-1", None, None, None)


class SwitchTests(unittest.TestCase):
    fields = [f("TEXTO")]

    def run_all(self):
        """Las tres entradas publicas con incumplimientos; devuelve las lineas emitidas."""

        capture = Capture(self)

        with capture():
            obs.observe_create("record_create", "cat-1", self.fields, {})
            obs.observe_update("record_update", "cat-1", self.fields, {"TEXTO": " "}, {"TEXTO": "x"})
            obs.observe_rows("import_insert", "cat-1", self.fields, [0], [[""], ["", "y"]])

        return capture.lines

    def setUp(self):
        warned = mock.patch.dict(obs._warned, {"invalid_mode": False})
        warned.start()
        self.addCleanup(warned.stop)

    def test_apagado_por_defecto_en_la_configuracion(self):
        self.assertEqual(Settings.model_fields["required_field_observation"].default, "off")

    def test_off_no_calcula_ni_registra(self):
        with observation("off"), mock.patch.object(obs, "required_fields", side_effect=AssertionError("no debe calcular")), \
                mock.patch.object(obs, "blank_kind", side_effect=AssertionError("no debe calcular")), self.assertNoLogs(LOGGER):
            self.assertEqual(self.run_all(), [])
            self.assertEqual(obs.observation_mode(), "off")

    def test_observe_registra_las_tres_entradas(self):
        for value in ("observe", " OBSERVE "):
            with observation(value):
                self.assertEqual(len(self.run_all()), 3, repr(value))

    def test_valor_invalido_equivale_a_off_y_avisa_una_sola_vez_sin_el_valor(self):
        for value in ("enforce", "on", "true", "1", "observ", SENTINEL, 5):
            obs._warned["invalid_mode"] = False

            with observation(value), self.assertLogs(LOGGER, "WARNING") as logs:
                self.assertEqual(self.run_all(), [], repr(value))

            self.assertEqual(len(logs.output), 1, repr(value))
            self.assertIn("required_field_observation_invalid_mode", logs.output[0])
            self.assertNotIn(SENTINEL, logs.output[0])
            self.assertNotIn("enforce", logs.output[0])

    def test_vacio_o_ausente_es_off_sin_aviso(self):
        for value in ("", None):
            with observation(value), self.assertNoLogs(LOGGER):
                self.assertEqual(self.run_all(), [], repr(value))

    def test_un_valor_invalido_en_el_entorno_no_impide_cargar_la_configuracion(self):
        with mock.patch.dict("os.environ", {"REQUIRED_FIELD_OBSERVATION": "enforce"}):
            loaded = Settings(_env_file=None, ftp_host="ftp.test.invalid", ftp_user="u", ftp_password="p")

        self.assertEqual(loaded.required_field_observation, "enforce")           # se carga; el observador lo trata como off

    def test_el_nombre_de_la_variable_de_entorno_activa_el_modo(self):
        with mock.patch.dict("os.environ", {"REQUIRED_FIELD_OBSERVATION": "observe"}):
            self.assertEqual(Settings(_env_file=None, ftp_host="ftp.test.invalid", ftp_user="u", ftp_password="p").required_field_observation, "observe")

    def test_si_leer_el_modo_falla_la_operacion_no_se_entera(self):
        with mock.patch.object(obs, "observation_mode", side_effect=RuntimeError(SENTINEL)), self.assertLogs(LOGGER, "WARNING") as logs:
            self.run_all()

        self.assertNotIn(SENTINEL, "\n".join(logs.output))


# Proceso hijo de StartupModeLogTests. El aislamiento va ANTES de importar la aplicacion: app.main construye el cliente de BigQuery al importarse. El proceso no hereda los mocks del padre.
# Sin cliente real, sin credenciales (google.auth.default falla si alguien lo llama) y sin red (conectar o resolver nombres falla). Los intentos se cuentan aunque alguien capture la excepcion.
_ISOLATED_BOOT = """
import socket, sys
from unittest import mock

sys.argv = ['test_startup']
attempts = {'credentials': 0, 'network': 0}


def forbidden(kind):
    def call(*args, **kwargs):
        attempts[kind] += 1
        raise RuntimeError('prohibido en la prueba de arranque: ' + kind)

    return call


socket.socket.connect = socket.socket.connect_ex = forbidden('network')
socket.getaddrinfo = socket.create_connection = forbidden('network')

with mock.patch('google.auth.default', forbidden('credentials')), mock.patch('google.cloud.bigquery.Client') as client:
    import app.main
    import app.main

print('ISOLATION client_built=%d client_calls=%d credentials=%d network=%d'
      % (client.call_count, len(client.return_value.mock_calls), attempts['credentials'], attempts['network']))
"""


class StartupModeLogTests(unittest.TestCase):
    """Arranque de app.main en un proceso aparte, en modo de prueba (no lee `.env`), con BigQuery simulado y sin credenciales ni red."""

    LINE = "required_field_observation_startup mode="
    ISOLATED = "ISOLATION client_built=1 client_calls=0 credentials=0 network=0"

    def boot(self, value):
        """Salida completa de un proceso que importa app.main dos veces. value=None: la variable no existe."""

        excluded = ("REQUIRED_FIELD_OBSERVATION", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_SERVICE_ACCOUNT_JSON")
        env = {k: v for k, v in os.environ.items() if k.upper() not in excluded}
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(BACKEND), env.get("PYTHONPATH"))))
        env["FTP_PASSWORD"] = OTHER_SENTINEL

        if value is not None:
            env["REQUIRED_FIELD_OBSERVATION"] = value

        with tempfile.TemporaryDirectory() as no_credentials:
            env.update({"CLOUDSDK_CONFIG": no_credentials, "NO_GCE_CHECK": "true"})
            result = subprocess.run([sys.executable, "-W", "ignore", "-c", _ISOLATED_BOOT], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)

        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertIn(self.ISOLATED, result.stdout.splitlines(), result.stdout)

        return result.stdout + result.stderr

    def assert_mode(self, output, mode):
        lines = [line for line in output.splitlines() if self.LINE in line]

        self.assertEqual(len(lines), 1, output)                     # una sola vez por proceso, aunque se importe de nuevo
        self.assertTrue(lines[0].endswith(self.LINE + mode), lines[0])
        self.assertIn("INFO", lines[0])
        self.assertNotIn(OTHER_SENTINEL, output)

    def test_off(self):
        self.assert_mode(self.boot("off"), "off")

    def test_observe_registra_el_modo_resuelto_no_el_texto_configurado(self):
        output = self.boot(" OBSERVE ")

        self.assert_mode(output, "observe")
        self.assertNotIn("OBSERVE", output)

    def test_variable_ausente(self):
        output = self.boot(None)

        self.assert_mode(output, "off")
        self.assertNotIn("required_field_observation_invalid_mode", output)

    def test_valor_invalido_es_off_avisa_una_vez_y_no_imprime_el_valor(self):
        output = self.boot(SENTINEL)

        self.assert_mode(output, "off")
        self.assertEqual(output.count("required_field_observation_invalid_mode"), 1, output)
        self.assertNotIn(SENTINEL, output)


class TruncationTests(unittest.TestCase):
    def event(self, fields, data, current=None):
        capture = Capture(self)

        with capture():
            if current is None:
                obs.observe_create("record_create", "cat-1", fields, data)
            else:
                obs.observe_update("record_update", "cat-1", fields, data, current)

        self.assertEqual(len(capture.lines), 1)

        return capture.events[0], capture.lines[0]

    def many(self, count, prefix="C"):
        return [f(f"{prefix}{i:03d}", campo_id=f"{prefix.lower()}-{i:03d}") for i in range(count)]

    def test_hasta_50_no_se_trunca(self):
        for count in (1, 49, 50):
            fields = self.many(count)
            event, _ = self.event(fields, {x["nombre_campo"]: "" for x in fields})

            self.assertEqual((len(event["violations"]), event["total_entries"], event["total_violations"], event["omitted_entries"], event["truncated"]), (count, count, count, 0, False))

    def test_51_y_200_se_recortan_a_50_conservando_los_totales(self):
        for count in (51, 200):
            fields = self.many(count)
            event, line = self.event(fields, {x["nombre_campo"]: " " for x in fields})

            self.assertEqual((len(event["violations"]), event["total_entries"], event["total_violations"], event["omitted_entries"], event["truncated"]), (50, count, count, count - 50, True))
            self.assertLess(len(line.encode()), 16 * 1024)

    def test_prioriza_lo_que_una_exigencia_futura_rechazaria(self):
        legacy, nuevos = self.many(60, "H"), self.many(10, "N")
        current = {**{x["nombre_campo"]: "" for x in legacy}, **{x["nombre_campo"]: "x" for x in nuevos}}
        event, _ = self.event(legacy + nuevos, {x["nombre_campo"]: "" for x in nuevos}, current)
        effects = [v["effect"] for v in event["violations"]]

        self.assertEqual(effects, ["would_reject"] * 10 + ["legacy"] * 40)
        self.assertEqual((event["total_violations"], event["total_entries"], event["omitted_entries"]), (70, 70, 20))

    def test_en_importaciones_el_total_cuenta_todas_las_filas_y_conserva_las_de_mayor_conteo(self):
        fields = self.many(60)
        rows = [["x"] + [""] * 60 for _ in range(3)] + [["x"] + [""] * 59 + ["lleno"]]
        capture = Capture(self)

        with capture():
            obs.observe_rows("import_insert", "cat-1", fields, list(range(1, 61)), rows)

        event = capture.events[0]
        self.assertEqual((event["total_violations"], event["total_entries"], len(event["violations"]), event["truncated"]), (59 * 4 + 3, 60, 50, True))
        self.assertEqual({v["count"] for v in event["violations"]}, {4})          # la de 3 filas queda fuera del recorte

    def test_el_recorte_es_estable(self):
        fields = self.many(80)
        data = {x["nombre_campo"]: "" for x in fields}

        self.assertEqual(self.event(fields, data)[1], self.event(list(reversed(fields)), data)[1])


# --- paridad: con observador y sin el, el comportamiento es identico ----------------------------------------------------------

OBSERVERS = ("observe_create", "observe_update", "observe_rows")


@contextlib.contextmanager
def observer_disabled():
    patches = [mock.patch.object(obs, name, lambda *a, **k: None) for name in OBSERVERS]

    for patch in patches:
        patch.start()

    try:
        yield
    finally:
        for patch in patches:
            patch.stop()


def outcome(call):
    try:
        return ("ok", call())
    except Exception as error:  # noqa: BLE001
        return (type(error).__name__, str(getattr(error, "detail", error)))


class Job:
    num_dml_affected_rows = 1

    def result(self):
        return []


class RecordServiceParityTests(unittest.TestCase):
    FIELDS = [f("TEXTO"), f("NUMERO", "INT64"), f("BANDERA", "BOOL"), f("LIBRE", obligatorio=False)]
    CATALOG = {"catalogo_id": "cat-1", "organizacion_id": "org-1", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t"}
    CASES = [
        {"TEXTO": "x", "NUMERO": 0, "BANDERA": False},
        {"TEXTO": "", "NUMERO": 1, "BANDERA": True},
        {"TEXTO": "   ", "NUMERO": 1, "BANDERA": True},
        {"TEXTO": None, "NUMERO": 1, "BANDERA": True},
        {"NUMERO": 1, "BANDERA": True},
        {"TEXTO": "x" * 121, "NUMERO": 1, "BANDERA": True},              # validacion existente: sigue rechazando
        {"TEXTO": "x", "NUMERO": 1, "BANDERA": True, "AJENO": 1},
        {},
    ]

    def execute(self, call):
        sent = []

        def query(sql, job_config=None):
            sent.append((" ".join(sql.split()).split(" VALUES")[0], sorted((p.name, str(p.value)) for p in job_config.query_parameters if p.name != "registro_id")))
            return Job()

        with mock.patch.object(catalog_service, "get_catalog", return_value=self.CATALOG), \
                mock.patch.object(catalog_service, "get_catalog_fields", return_value=self.FIELDS), \
                mock.patch.object(catalog_service, "assert_managed_table"), mock.patch.object(catalog_service, "assert_physical_columns"), \
                mock.patch.object(catalog_service, "_data_job_config", side_effect=lambda op, cat, params, kind=None: mock.Mock(query_parameters=params)), \
                mock.patch("app.services.catalog_service.bigquery_service") as bq, mock.patch("uuid.uuid4", return_value="rid-fijo"):
            bq.client.query.side_effect = query
            result = outcome(call)

        return result, sent

    def assert_parity(self, call):
        observed = self.execute(call)

        with observer_disabled():
            baseline = self.execute(call)

        self.assertEqual(observed, baseline)

        return observed

    def test_off_y_observe_se_comportan_igual(self):
        current = {"TEXTO": "antes", "NUMERO": 5, "BANDERA": True}

        for data in self.CASES:
            for call in (lambda data=data: catalog_service.create_record("cat-1", dict(data), USER),
                         lambda data=data: catalog_service.update_record("cat-1", "r1", dict(data), USER, current_record=dict(current))):
                with observation("off"):
                    off = self.execute(call)

                self.assertEqual(self.execute(call), off)

    def test_alta(self):
        statuses = [self.assert_parity(lambda data=data: catalog_service.create_record("cat-1", dict(data), USER))[0][0] for data in self.CASES]

        self.assertEqual(statuses, ["ok", "ok", "ok", "HTTPException", "HTTPException", "HTTPException", "HTTPException", "HTTPException"])

    def test_edicion(self):
        current = {"TEXTO": "antes", "NUMERO": 5, "BANDERA": True}

        for data in self.CASES:
            self.assert_parity(lambda data=data: catalog_service.update_record("cat-1", "r1", dict(data), USER, current_record=dict(current)))

    def test_alta_y_edicion_emiten_sin_valores_ni_usuario(self):
        capture = Capture(self)

        with capture():
            self.execute(lambda: catalog_service.create_record("cat-1", {"TEXTO": " ", "NUMERO": 0, "BANDERA": False, "LIBRE": SENTINEL}, USER))
            self.execute(lambda: catalog_service.update_record("cat-1", "r-secreto", {"TEXTO": "", "LIBRE": SENTINEL}, USER, current_record={"TEXTO": SENTINEL, "NUMERO": 1, "BANDERA": True}))

        self.assertEqual([e["operation"] for e in capture.events], ["record_create", "record_update"])

        for secret in (SENTINEL, USER, "r-secreto", "rid-fijo"):
            self.assertNotIn(secret, "\n".join(capture.lines))

    def test_correccion_historica_se_identifica(self):
        capture = Capture(self)

        with capture():
            self.execute(lambda: catalog_service.update_record("cat-1", "r1", {"TEXTO": ""}, USER, current_record={"TEXTO": "x"}, _temporal=True))

        self.assertEqual([e["operation"] for e in capture.events], ["historic_correction"])


class HistoricParityTests(TemporalBase):
    """Alta, nueva vigencia y reingreso del Historico con NOMBRE obligatorio."""

    def setUp(self):
        super().setUp()
        context = temporal_service.context("cat-1")

        for item in context["normal"]:
            if item["nombre_campo"] == "NOMBRE":
                self._original = item["obligatorio"]
                self._field = item
                item["obligatorio"] = True

        self.addCleanup(lambda: self._field.update(obligatorio=self._original))

    def run_twice(self, call):
        start = list(self.executed)

        def once():
            self.executed.clear()
            result = outcome(call)
            if result[0] == "ok":
                result = ("ok", {k: v for k, v in result[1].items() if k != "entidad_id"})
            return result, len(self.executed)

        observed = once()

        with observer_disabled():
            baseline = once()

        self.executed[:] = start
        self.assertEqual(observed, baseline)

        return observed

    def events_of(self, call):
        capture = Capture(self)

        with capture():
            outcome(call)

        return [(e["operation"], sorted((v["field_id"], v["state"], v["effect"]) for v in e["violations"])) for e in capture.events]

    def test_alta_historica(self):
        for values in ({"ID": "A9", "NOMBRE": "Ana"}, {"ID": "A9", "NOMBRE": " "}, {"ID": "A9", "NOMBRE": None}, {"ID": "A9"}, {"ID": " ", "NOMBRE": "Ana"}):
            self.run_twice(lambda values=values: temporal_service.create_entity("cat-1", dict(values), "u", "2026-01-01"))

        self.assertEqual(self.events_of(lambda: temporal_service.create_entity("cat-1", {"ID": "A9", "NOMBRE": ""}, "u", "2026-01-01")),
                         [("historic_create", [("nombre", "sent", "would_reject")])])

    def test_nueva_vigencia_con_valores_heredados_vacios(self):
        self.rows[-1] = row(2, date(2026, 3, 15), AGENCIA="Nogales", NOMBRE="")
        call = lambda: temporal_service.change("cat-1", E, {"AGENCIA": "Obregon"}, TODAY.isoformat(), 2, "u")

        self.run_twice(call)
        self.assertEqual(self.events_of(call), [("historic_new_version", [("nombre", "existing", "legacy")])])

    def test_reingreso(self):
        self.rows[-1] = row(2, date(2026, 3, 15), date(2026, 6, 1), AGENCIA="Nogales")
        call = lambda: temporal_service.reactivate("cat-1", E, "2026-09-01", 2, "u", {"NOMBRE": "  "})

        self.run_twice(call)
        self.assertEqual(self.events_of(call), [("historic_reactivate", [("nombre", "modified", "would_reject")])])


class HistoricImportParityTests(TemporalImportBase):
    fields = [import_field("ID", key=True, obligatorio=True), import_field("NOMBRE", obligatorio=True), import_field("AGENCIA", versioned=True)]

    def attempt(self, content):
        self.table.rows.clear()
        self.table.scripts.clear()
        result = outcome(lambda: catalog_import_service.import_historic_entities(dict(self.catalog), "a.csv", content.encode(), USER, None, "skip", "2026-01-01"))

        if result[0] == "ok":
            result = ("ok", {k: v for k, v in result[1].items() if k != "message"})

        return result, [r["values"] for r in self.table.rows]

    def test_igual_con_y_sin_observador(self):
        for content, expected in (("ID,NOMBRE,AGENCIA\nA1,Ana,N\n", "ok"), ("ID,NOMBRE,AGENCIA\nA1,   ,N\n", "TemporalRejection")):
            observed = self.attempt(content)

            with observer_disabled():
                baseline = self.attempt(content)

            self.assertEqual(observed, baseline)
            self.assertEqual(observed[0][0], expected, observed[0])

    def test_emite_la_fila_rechazada_sin_valores(self):
        capture = Capture(self)

        with capture():
            self.attempt(f"ID,NOMBRE,AGENCIA\n{SENTINEL},   ,{SENTINEL}\n")

        self.assertEqual([e["operation"] for e in capture.events], ["historic_import"])
        self.assertEqual(capture.violations(), [("nombre", "whitespace", "sent", "already_rejected", 1)])
        self.assertNotIn(SENTINEL, "\n".join(capture.lines))


# --- importaciones ------------------------------------------------------------------------------------------------------------


class ImportObservationTests(unittest.TestCase):
    FIELDS = [f("ID"), f("NOMBRE"), f("EDAD", "INT64"), f("FOTO", "IMAGEN"), f("NOTA", obligatorio=False)]
    HEADERS = ["ID", "NOMBRE", "EDAD", "NOTA"]
    ROWS = [["1", "Ana", "0", SENTINEL], ["2", "   ", "5", ""], ["3", "", "", "x"], ["", "", "", ""]]

    def columns_and_rows(self):
        headers, data = parse_file("a.csv", make_csv(self.HEADERS, self.ROWS))

        return match_columns(self.FIELDS, headers, ""), data

    def test_clasifica_columnas_omitidas_y_celdas_vacias_agregadas(self):
        columns, data = self.columns_and_rows()
        capture = Capture(self)

        with capture():
            obs.observe_rows("import_insert", "cat-1", self.FIELDS, columns, data)

        self.assertEqual(capture.violations(), [
            ("id-EDAD", "empty", "sent", "already_rejected", 1),
            ("id-FOTO", "missing", "omitted", "would_reject", 3),             # columna ausente: hoy se permite; la fila totalmente vacia no cuenta
            ("id-NOMBRE", "empty", "sent", "already_rejected", 1),
            ("id-NOMBRE", "whitespace", "sent", "already_rejected", 1),
        ])
        self.assertNotIn(SENTINEL, "\n".join(capture.lines))

    def test_filas_que_actualizan_no_cuentan_las_columnas_omitidas(self):
        columns, data = self.columns_and_rows()
        capture = Capture(self)

        with capture():
            obs.observe_rows("import_insert", "cat-1", self.FIELDS, columns, data, skip_rows={2})

        self.assertEqual([v for v in capture.violations() if v[0] == "id-FOTO"], [("id-FOTO", "missing", "omitted", "would_reject", 2)])

    def run_import(self, existing=None, **kwargs):
        # D4: con la foto obligatoria el archivo se rechaza completo antes de observar; aqui la foto es opcional.
        client = FakeClient(existing)
        fields = [f("FOTO", "IMAGEN", obligatorio=False) if field["nombre_campo"] == "FOTO" else field for field in self.FIELDS]

        with mock.patch.object(catalog_service, "get_catalog", return_value={"catalogo_id": "cat-1", "organizacion_id": "o", "proyecto_bigquery": "p", "dataset_bigquery": "d", "tabla_bigquery": "t"}), \
                mock.patch.object(catalog_service, "table_exists", return_value=True), mock.patch.object(catalog_service, "get_catalog_fields", return_value=fields), \
                mock.patch.object(catalog_service, "assert_physical_columns"), mock.patch("app.services.catalog_import_service.bigquery_service") as bq, \
                mock.patch("uuid.uuid4", return_value="rid-fijo"):
            bq.client = client
            result = outcome(lambda: catalog_import_service.import_records_into_catalog("cat-1", "a.csv", make_csv(self.HEADERS, self.ROWS), USER, **kwargs))

        return result, [(sql, {k: str(v) for k, v in params.items()}) for sql, params in client.calls]

    def test_importacion_en_off_es_igual_y_no_emite(self):
        capture = Capture(self)

        with observation("off"), capture():
            off = self.run_import()

        self.assertEqual(capture.lines, [])
        self.assertEqual(off, self.run_import())

    def test_importacion_igual_con_y_sin_observador_y_emite_una_sola_vez(self):
        capture = Capture(self)

        with capture():
            observed = self.run_import()

        with observer_disabled():
            baseline = self.run_import()

        self.assertEqual(observed, baseline)
        self.assertEqual(observed[0][0], "ok", observed[0])
        self.assertEqual([e["operation"] for e in capture.events], ["import_insert"])

        for secret in (SENTINEL, USER, "Ana"):
            self.assertNotIn(secret, "\n".join(capture.lines))


if __name__ == "__main__":
    unittest.main()
