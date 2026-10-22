"""A-24: metricas basadas en logs y politicas de alerta de Catalog Manager (Cloud Logging / Cloud Monitoring).

DRY-RUN por defecto: muestra el plan y, si hay sesion valida, el inventario de lo que ya existe. Solo con `--apply`
(y `--environment production`, un canal de notificacion aprobado y el nombre EXPLICITO del servicio de Cloud Run) crea:
  - metricas `catalog_manager_*` (una por evento de app/utils/ops_events.py);
  - politicas `Catalog Manager - *` (5xx, caida via uptime si se da la URL, y una por evento alertable);
Nunca modifica ni borra nada (crear-si-no-existe), no toca recursos de otros sistemas del proyecto compartido y solo
usa la cuenta bdccenter@grupogranauto.mx. Los umbrales son PROVISIONALES (docs/monitoreo-alertas.md).

    python scripts/configure_monitoring_alerts.py --service-name catalog-manager-api
    python scripts/configure_monitoring_alerts.py --service-name catalog-manager-api \\
        --notification-channel 1234567890 [--service-url https://....run.app] --environment production --apply
"""

import argparse
import re
import shutil
import subprocess
import sys
from urllib.parse import urlparse

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
METRIC_PREFIX = "catalog_manager_"
POLICY_PREFIX = "Catalog Manager - "
APP_LABEL = {"app": "catalog-manager"}
DOC = "docs/monitoreo-alertas.md"

# Unicos nombres de servicio admitidos (A-26 fijara el definitivo): nunca un servicio arbitrario del proyecto.
SERVICE_NAME = re.compile(r"catalog-manager-api(-prod)?")
CHANNEL_ID = re.compile(r"(?:projects/base-maestra-gn/notificationChannels/)?(\d{6,25})")

# (evento, nombre de metrica, severidad, ventana s, umbral "mayor que", descripcion)  -- TODO PROVISIONAL
EVENT_ALERTS = [
    ("AUDIT_WRITE_FAILED", "audit_write_failed", "CRITICAL", 300, 0,
     "Fallo de auditoria (A-16 es fail-open): una operacion pudo completarse sin su evento"),
    ("STARTUP_REJECTED", "startup_rejected", "ERROR", 300, 0,
     "El servicio no arranco por configuracion invalida (A-21)"),
    ("UNHANDLED_ERROR", "unhandled_error", "ERROR", 600, 4,
     "Errores no controlados (500 genericos) sostenidos"),
    ("BIGQUERY_FAILURE", "bigquery_failure", "ERROR", 600, 2,
     "Fallos inesperados de BigQuery repetidos (no cuenta los rechazos por presupuesto de A-09)"),
    ("FTP_FAILURE", "ftp_failure", "ERROR", 600, 2,
     "Fallos reales de conexion / subida / borrado de FTPS repetidos"),
    ("ACCESS_REJECTED", "access_rejected", "WARNING", 600, 20,
     "Pico de rechazos 403 de usuarios autenticados (ya acotados a uno por usuario/recurso/5 min)"),
    ("RATE_LIMITED", "rate_limited", "WARNING", 600, 30,
     "Pico de cubos de limite de frecuencia agotados (A-15)"),
]
FIVE_XX = ("http_5xx", "ERROR", 300, 5, "Respuestas 5xx de Cloud Run sostenidas")
UPTIME = ("uptime", "CRITICAL", 300, "El servicio no responde /health")
RESERVED_EVENTS = ("BACKUP_FAILED", "BACKUP_MISSING")      # sin politica: A-20 aun no tiene job programado


class Abort(Exception):
    pass


# --- validaciones (alcance cerrado) -------------------------------------------------------------------

def validate_service_name(name):
    if not name or not SERVICE_NAME.fullmatch(name):
        raise Abort(f"--service-name debe ser catalog-manager-api o catalog-manager-api-prod (recibido: {name!r}).")

    return name


def validate_channel(value):
    match = CHANNEL_ID.fullmatch((value or "").strip())

    if not match:
        raise Abort("--notification-channel debe ser el ID numerico del canal (o projects/base-maestra-gn/notificationChannels/ID).")

    return f"projects/{PROJECT}/notificationChannels/{match.group(1)}"


def validate_service_url(url, service_name):
    parsed = urlparse(url or "")

    if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.startswith(service_name):
        raise Abort("--service-url debe ser https y el host debe empezar por el nombre del servicio (no se vigilan otros hosts).")

    return parsed.hostname


def check_identity(run=subprocess.run, which=shutil.which, need_token=True):
    """Cuenta activa de gcloud = bdccenter. Devuelve el token, o None si no hay sesion y `need_token` es False."""

    gcloud = which("gcloud") or which("gcloud.cmd")

    if not gcloud:
        raise Abort("gcloud no esta instalado. No se hace nada.")

    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        raise Abort(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        if need_token:
            raise Abort(f"{ACCOUNT} no tiene una sesion valida (ejecutar `gcloud auth login`). No se hace nada.")

        return None

    return result.stdout.strip()


# --- definiciones -------------------------------------------------------------------------------------

def run_filter(service, extra=""):
    base = f'resource.type="cloud_run_revision" AND resource.labels.service_name="{service}"'

    return base + (f" AND {extra}" if extra else "")


def build_metrics(service):
    metrics = []

    for event, name, _severity, _window, _threshold, description in EVENT_ALERTS:
        metrics.append({
            "name": METRIC_PREFIX + name,
            "description": f"Catalog Manager (A-24): {description}",
            "filter": run_filter(service, f'jsonPayload.event="{event}" AND jsonPayload.environment="production"'),
            "metricDescriptor": {"metricKind": "DELTA", "valueType": "INT64", "unit": "1"},    # sin etiquetas: cardinalidad 1
        })

    return metrics


def _threshold_condition(display, metric_filter, window, threshold):
    return {
        "displayName": display,
        "conditionThreshold": {
            "filter": metric_filter,
            "comparison": "COMPARISON_GT",
            "thresholdValue": threshold,
            "duration": "0s",
            "aggregations": [{"alignmentPeriod": f"{window}s", "perSeriesAligner": "ALIGN_SUM",
                              "crossSeriesReducer": "REDUCE_SUM"}],
            "trigger": {"count": 1},
        },
    }


def _policy(name, severity, condition, channel, documentation):
    return {
        "displayName": POLICY_PREFIX + name,
        "combiner": "OR",
        "enabled": True,
        "severity": severity,
        "userLabels": {**APP_LABEL, "severity": severity.lower()},
        "conditions": [condition],
        "notificationChannels": [channel],
        "documentation": {"content": f"{documentation}. Investigar con el request_id del log. Guia: {DOC}", "mimeType": "text/markdown"},
    }


def build_policies(service, channel, uptime_check_id=None):
    policies = []
    name, severity, window, threshold, description = FIVE_XX

    policies.append(_policy(
        "5xx sostenidos", severity,
        _threshold_condition(
            "Cloud Run 5xx",
            run_filter(service, 'metric.type="run.googleapis.com/request_count" AND metric.labels.response_code_class="5xx"'),
            window, threshold),
        channel, description))

    for event, metric, severity, window, threshold, description in EVENT_ALERTS:
        policies.append(_policy(
            metric.replace("_", " "), severity,
            _threshold_condition(
                event, f'metric.type="logging.googleapis.com/user/{METRIC_PREFIX}{metric}" AND {run_filter(service)}',
                window, threshold),
            channel, description))

    if uptime_check_id:
        _, severity, window, description = UPTIME
        policies.append(_policy(
            "servicio caido (uptime /health)", severity,
            {
                "displayName": "Uptime /health",
                "conditionThreshold": {
                    "filter": f'metric.type="monitoring.googleapis.com/uptime_check/check_passed" AND metric.labels.check_id="{uptime_check_id}"',
                    "comparison": "COMPARISON_GT",
                    "thresholdValue": 1,
                    "duration": f"{window}s",
                    "aggregations": [{"alignmentPeriod": "60s", "perSeriesAligner": "ALIGN_NEXT_OLDER",
                                      "crossSeriesReducer": "REDUCE_COUNT_FALSE", "groupByFields": ["resource.label.*"]}],
                    "trigger": {"count": 1},
                },
            },
            channel, description))

    return policies


def build_uptime(host):
    return {
        "displayName": "Catalog Manager - /health",
        "monitoredResource": {"type": "uptime_url", "labels": {"project_id": PROJECT, "host": host}},
        "httpCheck": {"path": "/health", "port": 443, "useSsl": True, "validateSsl": True, "requestMethod": "GET"},
        "period": "60s",
        "timeout": "10s",
        "userLabels": APP_LABEL,
    }


# --- API REST (solo requests; sin dependencias nuevas) ---------------------------------------------------

class Api:
    def __init__(self, token, session=None):
        import requests

        self.http = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _call(self, method, url, **kwargs):
        response = self.http.request(method, url, headers=self.headers, timeout=30, **kwargs)

        if response.status_code >= 400:
            # Sin el cuerpo de la respuesta: puede incluir datos del recurso.
            raise Abort(f"{method} {url.split('?')[0].split('/v')[-1]} -> HTTP {response.status_code}")

        return response.json() if response.content else {}

    def list_metrics(self):
        data = self._call("GET", f"https://logging.googleapis.com/v2/projects/{PROJECT}/metrics?pageSize=1000")
        return [m["name"] for m in data.get("metrics", [])]

    def create_metric(self, body):
        return self._call("POST", f"https://logging.googleapis.com/v2/projects/{PROJECT}/metrics", json=body)

    def list_policies(self):
        data = self._call("GET", f"https://monitoring.googleapis.com/v3/projects/{PROJECT}/alertPolicies?pageSize=500")
        return [p["displayName"] for p in data.get("alertPolicies", [])]

    def create_policy(self, body):
        return self._call("POST", f"https://monitoring.googleapis.com/v3/projects/{PROJECT}/alertPolicies", json=body)

    def list_uptime(self):
        data = self._call("GET", f"https://monitoring.googleapis.com/v3/projects/{PROJECT}/uptimeCheckConfigs?pageSize=500")
        return {c["displayName"]: c["name"] for c in data.get("uptimeCheckConfigs", [])}

    def create_uptime(self, body):
        return self._call("POST", f"https://monitoring.googleapis.com/v3/projects/{PROJECT}/uptimeCheckConfigs", json=body)

    def channel_summary(self, channel):
        """Solo tipo / nombre / estado del canal (nunca sus etiquetas: pueden llevar correos o webhooks)."""

        data = self._call("GET", f"https://monitoring.googleapis.com/v3/{channel}")

        return {"type": data.get("type"), "displayName": data.get("displayName"), "enabled": data.get("enabled", True)}


# --- orquestacion --------------------------------------------------------------------------------------

def run(args, api, log=print):
    """Devuelve el resumen de acciones. `api` puede ser None (dry-run sin sesion: se omite el inventario)."""

    service = validate_service_name(args.service_name)
    channel = validate_channel(args.notification_channel) if args.notification_channel else None
    host = validate_service_url(args.service_url, service) if args.service_url else None

    if args.apply:
        if args.environment != "production":
            raise Abort("Escribir exige --environment production (A-21). No se hace nada.")
        if not channel:
            raise Abort("Falta --notification-channel (canal aprobado): las alertas no se crean sin notificacion. No se hace nada.")
        if api is None:
            raise Abort("Se requiere sesion valida de bdccenter para --apply.")
    elif args.environment not in (None, "production"):
        raise Abort("Estas alertas son de production; no existe modo development.")

    metrics = build_metrics(service)
    policies = build_policies(service, channel or f"projects/{PROJECT}/notificationChannels/PENDIENTE", uptime_check_id="UPTIME_CHECK_ID" if host else None)

    existing_metrics = set(api.list_metrics()) if api else None
    existing_policies = set(api.list_policies()) if api else None
    existing_uptime = api.list_uptime() if api and host else {}

    if api and channel:
        summary = api.channel_summary(channel)
        log(f"Canal de notificacion: tipo={summary['type']} nombre={summary['displayName']} habilitado={summary['enabled']}")
    elif not channel:
        log("Canal de notificacion: PENDIENTE (sin canal aprobado no se puede aplicar)")

    log(f"Servicio: {service} | proyecto: {PROJECT} | produccion | umbrales PROVISIONALES")
    log(f"Eventos reservados sin politica (A-20 sin job programado): {', '.join(RESERVED_EVENTS)}")
    actions = []

    for metric in metrics:
        state = "desconocido (sin inventario)" if existing_metrics is None else ("EXISTE" if metric["name"] in existing_metrics else "CREAR")
        actions.append(("metric", metric["name"], state))

        if args.apply and state == "CREAR":
            api.create_metric(metric)

    uptime_id = None

    if host:
        uptime = build_uptime(host)
        present = uptime["displayName"] in existing_uptime
        actions.append(("uptime", uptime["displayName"], "EXISTE" if present else ("CREAR" if api else "desconocido (sin inventario)")))

        if args.apply and not present:
            uptime_id = api.create_uptime(uptime)["name"].rsplit("/", 1)[-1]
        elif present:
            uptime_id = existing_uptime[uptime["displayName"]].rsplit("/", 1)[-1]

        if uptime_id:
            policies = build_policies(service, channel, uptime_check_id=uptime_id)

    for policy in policies:
        name = policy["displayName"]
        state = "desconocido (sin inventario)" if existing_policies is None else ("EXISTE" if name in existing_policies else "CREAR")
        actions.append(("policy", name, state))

        if args.apply and state == "CREAR" and (not host or uptime_id or "uptime" not in name):
            api.create_policy(policy)

    for kind, name, state in actions:
        log(f"  [{state}] {kind}: {name}")

    log("Hecho." if args.apply else "Dry-run: no se creo nada. Usa --apply (con canal y --environment production).")

    return actions


def main(argv=None, api=None, identity=check_identity):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--service-name", required=True, help="catalog-manager-api | catalog-manager-api-prod")
    parser.add_argument("--notification-channel", help="ID del canal de notificacion aprobado")
    parser.add_argument("--service-url", help="URL https del servicio, para el uptime check de /health")
    parser.add_argument("--environment", help="obligatorio con --apply: production")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)

    try:
        token = identity(need_token=args.apply)

        if api is None and token:
            api = Api(token)

        run(args, api)
    except Abort as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
