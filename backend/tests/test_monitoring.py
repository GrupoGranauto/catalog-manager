"""A-24: eventos operativos alertables (app/utils/ops_events.py) y scripts/configure_monitoring_alerts.py.

Sin Cloud Monitoring real: el cliente REST es un doble. Un evento registrado no es una alerta: aqui se prueba que los
campos son estables y sin datos sensibles y que el script solo crea lo permitido.
"""

import contextvars
import ftplib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from google.api_core import exceptions as google_exceptions

from app.services.audit_service import AuditAction, audit_service
from app.utils import authorization as az
from app.utils import error_handling as eh
from app.utils import ops_events as ops
from app.utils import rate_limit as rl

BACKEND = Path(__file__).resolve().parent.parent
SCRIPT = BACKEND.parent / "scripts" / "configure_monitoring_alerts.py"
spec = importlib.util.spec_from_file_location("configure_monitoring_alerts", SCRIPT)
mon = importlib.util.module_from_spec(spec)
sys.modules["configure_monitoring_alerts"] = mon
spec.loader.exec_module(mon)

UUID = "5c85c1c2-0000-4000-8000-000000000001"
SECRETS = ("Bearer " + "eyJhbGciOiJSUzI1NiJ9" + ".eyJzdWIiOiJ4In0" + ".firmafirma1234", "SuperSecreto123", "ftp-password-real",
           "cliente@empresa.mx", "SELECT * FROM `p.d.usuarios`", "+52 55 1234 5678")


def captured(call):
    with mock.patch.object(ops.logger, "propagate", False), self_assert_logs() as cm:
        call()

    return cm


class self_assert_logs:
    """assertLogs sin necesitar una instancia de TestCase."""

    def __enter__(self):
        self.case = unittest.TestCase()
        self.ctx = self.case.assertLogs("app.ops", level="INFO")
        self.cm = self.ctx.__enter__()

        return self.cm

    def __exit__(self, *exc):
        return self.ctx.__exit__(*exc)


def events_of(cm):
    return [record.ops for record in cm.records]


# ---------------------------------------------------------------------------
# 1) Eventos: nombres estables, entorno, request_id
# ---------------------------------------------------------------------------
class EventShape(unittest.TestCase):
    def test_nombres_de_evento_estables(self):
        self.assertEqual({e.value for e in ops.OpsEvent}, {
            "UNHANDLED_ERROR", "AUDIT_WRITE_FAILED", "BIGQUERY_FAILURE", "FTP_FAILURE", "ACCESS_REJECTED",
            "RATE_LIMITED", "STARTUP_REJECTED", "BACKUP_FAILED", "BACKUP_MISSING", "VALIDATION_REJECTED"})

    def test_el_evento_lleva_severidad_mensaje_evento_y_entorno(self):
        cm = captured(lambda: ops.emit(ops.OpsEvent.AUDIT_WRITE_FAILED, ops.Severity.CRITICAL, error_type="ValueError"))
        (event,) = events_of(cm)

        self.assertEqual(event["event"], "AUDIT_WRITE_FAILED")
        self.assertEqual(event["message"], "AUDIT_WRITE_FAILED")
        self.assertEqual(event["severity"], "CRITICAL")
        self.assertEqual(event["environment"], "test")                 # la suite corre en `test` (A-21)
        self.assertEqual(cm.records[0].levelno, 50)

    def test_el_request_id_de_la_peticion_se_incluye(self):
        token = eh._request_id.set(UUID)

        try:
            (event,) = events_of(captured(lambda: ops.emit(ops.OpsEvent.RATE_LIMITED, ops.Severity.WARNING)))
        finally:
            eh._request_id.reset(token)

        self.assertEqual(event["request_id"], UUID)

    def test_sin_peticion_el_request_id_es_el_neutro_y_se_descarta(self):
        (event,) = events_of(captured(lambda: ops.emit(ops.OpsEvent.RATE_LIMITED, ops.Severity.WARNING)))

        self.assertNotIn("request_id", event)                          # "-" no es un UUID

    def test_el_entorno_se_puede_fijar_y_solo_admite_valores_conocidos(self):
        (event,) = events_of(captured(lambda: ops.emit(ops.OpsEvent.STARTUP_REJECTED, ops.Severity.CRITICAL, environment="production")))
        self.assertEqual(event["environment"], "production")

        (event,) = events_of(captured(lambda: ops.emit(ops.OpsEvent.STARTUP_REJECTED, ops.Severity.CRITICAL, environment="prod-x")))
        self.assertEqual(event["environment"], "test")                 # valor desconocido: el del servicio

    def test_emit_nunca_lanza(self):
        with mock.patch.object(ops, "build_event", side_effect=RuntimeError("x")):
            ops.emit(ops.OpsEvent.UNHANDLED_ERROR)

    def test_la_salida_es_una_linea_json(self):
        record = ops.build_event(ops.OpsEvent.FTP_FAILURE, ops.Severity.ERROR, "production", error_type="error_perm")
        formatted = ops.JsonFormatter().format(SimpleNamespace(ops=record))

        self.assertEqual(json.loads(formatted), record)
        self.assertNotIn("\n", formatted)


# ---------------------------------------------------------------------------
# 2) Privacidad
# ---------------------------------------------------------------------------
class Privacy(unittest.TestCase):
    def test_solo_campos_permitidos(self):
        record = ops.build_event(
            ops.OpsEvent.UNHANDLED_ERROR, ops.Severity.ERROR,
            authorization=SECRETS[0], password=SECRETS[1], ftp_password=SECRETS[2], email=SECRETS[3], sql=SECRETS[4],
            phone=SECRETS[5], body="fila completa", stacktrace="Traceback...", token="abc", usuario_id="u1",
            catalog_id="c1", registro_id="r1", route="/catalogs/{catalog_id}", status_code=500,
        )

        self.assertEqual(set(record), {"severity", "message", "event", "environment", "route", "status_code"})

    def test_valores_con_formato_invalido_se_descartan_no_se_limpian(self):
        record = ops.build_event(
            ops.OpsEvent.UNHANDLED_ERROR, ops.Severity.ERROR,
            route=f"/catalogs/{SECRETS[3]}/records", error_type=SECRETS[4], resource_type="BigQuery; DROP", category=SECRETS[1],
            permission="read", action=SECRETS[2], method="get", status_code=99999, request_id=SECRETS[0],
        )

        self.assertEqual(set(record), {"severity", "message", "event", "environment"})

    def test_la_ruta_es_la_plantilla_nunca_la_url_con_ids(self):
        self.assertIn("route", ops.build_event(ops.OpsEvent.UNHANDLED_ERROR, ops.Severity.ERROR, route="/catalogs/{catalog_id}/export"))
        self.assertNotIn("route", ops.build_event(ops.OpsEvent.UNHANDLED_ERROR, ops.Severity.ERROR, route="/catalogs/a b?x=1"))

    def test_un_error_solo_aporta_el_nombre_de_su_clase_nunca_su_mensaje(self):
        error = ValueError(" ".join(SECRETS))
        (event,) = events_of(captured(lambda: ops.emit_error(error, route="/x")))
        dumped = json.dumps(event)

        self.assertEqual(event["error_type"], "ValueError")

        for secret in SECRETS:
            self.assertNotIn(secret, dumped)

    def test_la_auditoria_fallida_no_filtra_el_mensaje_de_la_excepcion(self):
        actor = {"usuario_id": "u1", "email": SECRETS[3]}

        with mock.patch.object(audit_service, "build_row", return_value={}), \
                mock.patch.object(audit_service, "_write", side_effect=RuntimeError(" ".join(SECRETS))), \
                self.assertLogs("app", level="ERROR"):
            cm = captured(lambda: audit_service.event(actor, AuditAction.CREATE_RECORD))

        (event,) = events_of(cm)
        dumped = json.dumps(event)

        self.assertEqual((event["event"], event["severity"], event["error_type"]), ("AUDIT_WRITE_FAILED", "CRITICAL", "RuntimeError"))
        self.assertEqual(event["action"], "CREATE_RECORD")

        for secret in SECRETS:
            self.assertNotIn(secret, dumped)

    def test_los_eventos_de_acceso_y_limite_no_llevan_identidad_ni_recurso(self):
        user = {"usuario_id": "u-secreto-1", "email": SECRETS[3]}

        with mock.patch.object(audit_service, "event", return_value=True):
            cm = captured(lambda: az._deny(user, "orgA-secreta", "catalogo-secreto", az.Permission.READ))

        (event,) = events_of(cm)
        dumped = json.dumps(event)

        self.assertEqual((event["event"], event["permission"], event["status_code"]), ("ACCESS_REJECTED", "READ", 403))

        for private in ("u-secreto-1", "orgA-secreta", "catalogo-secreto", SECRETS[3]):
            self.assertNotIn(private, dumped)

        with self.assertLogs("app", level="WARNING"):
            cm = captured(lambda: rl._log_rejection(rl.Category.EXPORT, "usuario-uuid-123", "/catalogs/{catalog_id}/export"))

        (event,) = events_of(cm)
        self.assertEqual((event["event"], event["category"], event["status_code"]), ("RATE_LIMITED", "EXPORT", 429))
        self.assertNotIn("usuario-uuid-123", json.dumps(event))

    def test_ninguna_etiqueta_de_metrica_usa_request_id_correo_ni_ids(self):
        for metric in mon.build_metrics("catalog-manager-api"):
            self.assertNotIn("labels", metric["metricDescriptor"])      # sin etiquetas: cardinalidad 1
            self.assertNotIn("labelExtractors", metric)


# ---------------------------------------------------------------------------
# 3) Ruido: lo individual no alerta
# ---------------------------------------------------------------------------
class Noise(unittest.TestCase):
    def test_treinta_rechazos_del_mismo_usuario_y_recurso_generan_un_solo_evento(self):
        rl.rate_limiter.reset()
        user = {"usuario_id": "u-ruido"}

        with mock.patch.object(audit_service, "event", return_value=True):
            cm = captured(lambda: [az._deny(user, "orgA", "c1", az.Permission.EXPORT) for _ in range(30)])

        self.assertEqual(len(events_of(cm)), 1)

    def test_el_script_no_define_politicas_para_401_403_429_individuales(self):
        names = " ".join(p["displayName"].lower() for p in mon.build_policies("catalog-manager-api", "projects/p/notificationChannels/123456"))

        self.assertNotIn("401", names)
        self.assertNotIn("403", names)
        self.assertNotIn("429", names)

        thresholds = {e[1]: e[4] for e in mon.EVENT_ALERTS}

        self.assertGreater(thresholds["access_rejected"], 1)         # pico, no uno por evento
        self.assertGreater(thresholds["rate_limited"], 1)
        self.assertGreater(thresholds["bigquery_failure"], 0)        # repeticion
        self.assertGreater(thresholds["ftp_failure"], 0)

    def test_audit_y_arranque_alertan_con_una_sola_ocurrencia(self):
        thresholds = {e[1]: e[4] for e in mon.EVENT_ALERTS}

        self.assertEqual(thresholds["audit_write_failed"], 0)
        self.assertEqual(thresholds["startup_rejected"], 0)


# ---------------------------------------------------------------------------
# 4) Clasificacion de errores y puntos de emision
# ---------------------------------------------------------------------------
class Classification(unittest.TestCase):
    def test_bigquery_ftp_y_generico(self):
        self.assertEqual(ops.classify_error(google_exceptions.ServiceUnavailable("x")), (ops.OpsEvent.BIGQUERY_FAILURE, "bigquery"))
        self.assertEqual(ops.classify_error(ftplib.error_perm("530 login")), (ops.OpsEvent.FTP_FAILURE, "ftp"))
        self.assertEqual(ops.classify_error(ValueError("x")), (ops.OpsEvent.UNHANDLED_ERROR, None))

    def test_un_error_levantado_en_ftp_service_es_de_ftp(self):
        from app.services import ftp_service as ftp_module

        try:
            ftp_module.ftp_service.build_folder("", "x")                 # falla validando
        except Exception as error:
            result = ops.classify_error(error)
        else:
            result = None

        # La clasificacion por traceback no depende del mensaje: o es FTP (levanto ftp_service) o generico, nunca BigQuery.
        self.assertNotEqual(result[0] if result else None, ops.OpsEvent.BIGQUERY_FAILURE)

    def test_error_no_controlado_emite_evento_con_plantilla_de_ruta(self):
        scope = {"method": "GET", "path": "/catalogs/abc-123/export", "request_id": UUID,
                 "route": SimpleNamespace(path="/catalogs/{catalog_id}/export")}

        with self.assertLogs("app", level="ERROR"):
            cm = captured(lambda: eh.log_unhandled(scope, google_exceptions.InternalServerError("select * ...")))

        (event,) = events_of(cm)

        self.assertEqual(event["event"], "BIGQUERY_FAILURE")
        self.assertEqual(event["route"], "/catalogs/{catalog_id}/export")
        self.assertEqual(event["request_id"], UUID)
        self.assertNotIn("abc-123", json.dumps(event))

    def test_emit_error_sin_argumento_usa_la_excepcion_en_curso(self):
        try:
            raise ftplib.error_temp("421 timeout")
        except Exception:
            cm = captured(lambda: ops.emit_error(route="/images/catalogs/{catalog_id}/records/{registro_id}", method="POST"))

        (event,) = events_of(cm)
        self.assertEqual((event["event"], event["error_type"]), ("FTP_FAILURE", "error_temp"))


class StartupRejected(unittest.TestCase):
    def test_configuracion_invalida_emite_un_evento_antes_de_terminar_sin_secretos(self):
        env = {k: v for k, v in os.environ.items() if k not in ("ENVIRONMENT", "CATALOG_MANAGER_DATASET", "CORS_ORIGINS")}
        env.update({"ENVIRONMENT": "production", "CATALOG_MANAGER_DATASET": "catalog_manager_dev", "FTP_HOST": "ftp.example.com",
                    "FTP_USER": "usuario-ftp", "FTP_PASSWORD": "SuperSecreto123", "CORS_ORIGINS": "https://catalogos.example.com",
                    "PYTHONPATH": str(BACKEND)})
        result = subprocess.run([sys.executable, "-W", "ignore", "-c", "import app.config"], cwd=BACKEND, env=env,
                                capture_output=True, text=True, timeout=60)

        self.assertNotEqual(result.returncode, 0)

        lines = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{") and "STARTUP_REJECTED" in line]

        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["event"], lines[0]["severity"], lines[0]["environment"]), ("STARTUP_REJECTED", "CRITICAL", "production"))
        self.assertEqual(lines[0]["error_type"], "ValidationError")
        self.assertNotIn("SuperSecreto123", json.dumps(lines[0]))


# ---------------------------------------------------------------------------
# 5) Script de configuracion
# ---------------------------------------------------------------------------
class FakeApi:
    def __init__(self):
        self.metrics, self.policies, self.uptime, self.calls = [], [], {}, []

    def list_metrics(self):
        return list(self.metrics)

    def create_metric(self, body):
        self.calls.append(("metric", body["name"]))
        self.metrics.append(body["name"])

    def list_policies(self):
        return list(self.policies)

    def create_policy(self, body):
        self.calls.append(("policy", body["displayName"]))
        self.policies.append(body["displayName"])

    def list_uptime(self):
        return dict(self.uptime)

    def create_uptime(self, body):
        self.calls.append(("uptime", body["displayName"]))
        self.uptime[body["displayName"]] = f"projects/p/uptimeCheckConfigs/{body['displayName'][-6:]}"
        return {"name": self.uptime[body["displayName"]]}

    def channel_summary(self, channel):
        return {"type": "email", "displayName": "canal aprobado", "enabled": True}


def args(**overrides):
    base = dict(service_name="catalog-manager-api", notification_channel=None, service_url=None, environment=None, apply=False)
    base.update(overrides)

    return SimpleNamespace(**base)


QUIET = lambda *_: None


class ConfigureScript(unittest.TestCase):
    def test_dry_run_no_escribe_nada(self):
        api = FakeApi()
        actions = mon.run(args(notification_channel="1234567890", environment="production"), api, QUIET)

        self.assertEqual(api.calls, [])
        self.assertTrue(all(state == "CREAR" for _, _, state in actions))

    def test_dry_run_funciona_sin_sesion_ni_canal(self):
        actions = mon.run(args(), None, QUIET)

        self.assertTrue(actions)
        self.assertTrue(all("desconocido" in state for _, _, state in actions))

    def test_apply_sin_canal_falla(self):
        with self.assertRaises(mon.Abort):
            mon.run(args(apply=True, environment="production"), FakeApi(), QUIET)

    def test_apply_sin_environment_production_falla(self):
        for env in (None, "development"):
            with self.assertRaises(mon.Abort):
                mon.run(args(apply=True, environment=env, notification_channel="1234567890"), FakeApi(), QUIET)

    def test_apply_sin_sesion_falla(self):
        with self.assertRaises(mon.Abort):
            mon.run(args(apply=True, environment="production", notification_channel="1234567890"), None, QUIET)

    def test_el_nombre_del_servicio_es_obligatorio_y_acotado(self):
        for bad in (None, "", "inventario-api", "catalog-manager-api; rm", "catalog-manager-api-dev", "*", "cloudtalk-allcalls"):
            with self.subTest(service=bad):
                with self.assertRaises(mon.Abort):
                    mon.validate_service_name(bad)

        for good in ("catalog-manager-api", "catalog-manager-api-prod"):
            self.assertEqual(mon.validate_service_name(good), good)

    def test_el_canal_es_un_id_no_un_correo_ni_un_webhook(self):
        for bad in ("a@b.mx", "https://hooks.example.com/x", "projects/otro/notificationChannels/123456", "12", ""):
            with self.subTest(channel=bad):
                with self.assertRaises(mon.Abort):
                    mon.validate_channel(bad)

        self.assertEqual(mon.validate_channel("1234567890"), "projects/base-maestra-gn/notificationChannels/1234567890")

    def test_el_uptime_solo_apunta_al_servicio_de_catalog_manager(self):
        for bad in ("http://catalog-manager-api-x.run.app", "https://inventario-api-x.run.app", "https://evil.example.com", "no-url"):
            with self.subTest(url=bad):
                with self.assertRaises(mon.Abort):
                    mon.validate_service_url(bad, "catalog-manager-api")

        self.assertEqual(mon.validate_service_url("https://catalog-manager-api-abc-uc.a.run.app", "catalog-manager-api"),
                         "catalog-manager-api-abc-uc.a.run.app")

    def test_apply_crea_lo_esperado_y_es_idempotente(self):
        api = FakeApi()
        options = dict(apply=True, environment="production", notification_channel="1234567890",
                       service_url="https://catalog-manager-api-abc-uc.a.run.app")
        mon.run(args(**options), api, QUIET)
        first = list(api.calls)

        self.assertEqual(sum(1 for kind, _ in first if kind == "metric"), len(mon.EVENT_ALERTS))
        self.assertEqual(sum(1 for kind, _ in first if kind == "uptime"), 1)
        self.assertEqual(sum(1 for kind, _ in first if kind == "policy"), len(mon.EVENT_ALERTS) + 2)     # eventos + 5xx + uptime

        mon.run(args(**options), api, QUIET)

        self.assertEqual(api.calls, first, "la segunda ejecucion no crea nada")

    def test_todo_recurso_pertenece_a_catalog_manager_y_esta_acotado_al_servicio(self):
        service = "catalog-manager-api"

        for metric in mon.build_metrics(service):
            self.assertTrue(metric["name"].startswith("catalog_manager_"))
            self.assertIn(f'resource.labels.service_name="{service}"', metric["filter"])
            self.assertIn('jsonPayload.environment="production"', metric["filter"])
            self.assertIn("jsonPayload.event=", metric["filter"])
            self.assertNotEqual(metric["filter"].strip(), "severity>=ERROR")

        for policy in mon.build_policies(service, "projects/base-maestra-gn/notificationChannels/123456", "abc"):
            self.assertTrue(policy["displayName"].startswith("Catalog Manager - "))
            self.assertEqual(policy["userLabels"]["app"], "catalog-manager")
            self.assertEqual(policy["notificationChannels"], ["projects/base-maestra-gn/notificationChannels/123456"])
            self.assertIn(policy["severity"], {"CRITICAL", "ERROR", "WARNING"})

            condition = policy["conditions"][0]["conditionThreshold"]

            if "uptime_check" not in condition["filter"]:
                self.assertIn(f'resource.labels.service_name="{service}"', condition["filter"])

    def test_severidades_no_son_todas_criticas(self):
        severities = {p["severity"] for p in mon.build_policies("catalog-manager-api", "projects/base-maestra-gn/notificationChannels/123456", "abc")}

        self.assertEqual(severities, {"CRITICAL", "ERROR", "WARNING"})

    def test_los_eventos_reservados_de_backup_no_tienen_politica(self):
        self.assertEqual(set(mon.RESERVED_EVENTS), {"BACKUP_FAILED", "BACKUP_MISSING"})
        self.assertFalse({e[0] for e in mon.EVENT_ALERTS} & set(mon.RESERVED_EVENTS))

    def test_cada_evento_alertable_del_script_existe_en_el_codigo(self):
        self.assertTrue({e[0] for e in mon.EVENT_ALERTS} <= {e.value for e in ops.OpsEvent})

    def test_sin_costos_ni_secretos_en_las_definiciones(self):
        text = json.dumps([mon.build_metrics("catalog-manager-api"),
                           mon.build_policies("catalog-manager-api", "projects/base-maestra-gn/notificationChannels/123456", "abc")]).lower()

        for forbidden in ("budget", "billing", "webhook", "password", "token", "secret"):
            self.assertNotIn(forbidden, text)

    def test_identidad_distinta_de_bdccenter_aborta_sin_pedir_token(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return SimpleNamespace(stdout="otra@grupogranauto.mx", returncode=0)

        with self.assertRaises(mon.Abort):
            mon.check_identity(run=run, which=lambda name: "gcloud")

        self.assertEqual(len(calls), 1)

    def test_sin_sesion_valida_el_dry_run_sigue_y_apply_aborta(self):
        def run(cmd, **kwargs):
            if "get-value" in cmd:
                return SimpleNamespace(stdout=mon.ACCOUNT, returncode=0)
            return SimpleNamespace(stdout="", returncode=1)

        self.assertIsNone(mon.check_identity(run=run, which=lambda name: "gcloud", need_token=False))

        with self.assertRaises(mon.Abort):
            mon.check_identity(run=run, which=lambda name: "gcloud", need_token=True)

    def test_main_no_crea_cliente_real_si_la_identidad_es_incorrecta(self):
        def identity(need_token):
            raise mon.Abort("cuenta incorrecta")

        with self.assertRaises(SystemExit):
            mon.main(["--service-name", "catalog-manager-api", "--apply"], identity=identity)

    def test_el_cliente_rest_nunca_imprime_el_cuerpo_de_la_respuesta(self):
        class Session:
            def request(self, *a, **k):
                return SimpleNamespace(status_code=403, content=b"x", json=lambda: {"error": "secreto@empresa.mx"})

        api = mon.Api("token-falso", session=Session())

        with self.assertRaises(mon.Abort) as ctx:
            api.list_metrics()

        self.assertNotIn("secreto@empresa.mx", str(ctx.exception))
        self.assertIn("403", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
