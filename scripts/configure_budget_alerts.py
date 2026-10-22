"""A-25: presupuesto con alertas al 50 / 90 / 100 % del gasto del proyecto base-maestra-gn.

DRY-RUN por defecto: consulta (solo lectura) lo que puede y muestra el plan y por que NO se podria aplicar. `--apply`
exige TODO: identidad bdccenter, proyecto permitido, cuenta de facturacion vinculada = la esperada, permiso de
presupuestos sobre esa cuenta, API Cloud Billing Budget YA habilitada (este script jamas la habilita), moneda leida de
la cuenta (no se asume ninguna moneda), `--monthly-amount` explicito, canal de notificacion aprobado y
`--environment production`. Solo CREA (si ya existe uno equivalente: SKIPPED_EXISTS); no modifica ni borra
presupuestos, no apaga nada y no toma acciones automaticas.

IMPORTANTE: base-maestra-gn es un proyecto COMPARTIDO: el presupuesto mide el gasto TOTAL del proyecto, no el costo
exclusivo de Catalog Manager (docs/presupuesto-costos.md).

    python scripts/configure_budget_alerts.py                                    # dry-run
    python scripts/configure_budget_alerts.py --monthly-amount <N> --notification-channel <ID> \\
        --environment production --apply                                        # solo con permiso de Billing
"""

import argparse
import re
import shutil
import subprocess
import sys
from decimal import Decimal, InvalidOperation

ACCOUNT = "bdccenter@grupogranauto.mx"
ALLOWED_PROJECT = "base-maestra-gn"                    # unico proyecto permitido (no hay --project)
EXPECTED_BILLING_SUFFIX = "885FEA"                     # solo el final: el ID completo no se guarda en el repositorio
BUDGET_NAME = "Catalog Manager - base-maestra-gn (proyecto compartido)"
THRESHOLDS = (0.5, 0.9, 1.0)                           # oficiales de A-25: 50 % / 90 % / 100 %
BUDGET_API = "billingbudgets.googleapis.com"
CHANNEL_ID = re.compile(r"(?:projects/base-maestra-gn/notificationChannels/)?(\d{6,25})")
PENDING = "PENDIENTE"


class Abort(Exception):
    pass


def mask(billing_account):
    return "******" + billing_account[-6:] if billing_account else PENDING


def check_identity(run=subprocess.run, which=shutil.which, need_token=True):
    gcloud = which("gcloud") or which("gcloud.cmd")

    if not gcloud:
        raise Abort("gcloud no esta instalado. No se hace nada.")

    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        raise Abort(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        if need_token:
            raise Abort(f"{ACCOUNT} no tiene una sesion valida (gcloud auth login). No se hace nada.")

        return None

    return result.stdout.strip()


def parse_amount(value):
    """Monto mensual explicito (> 0). Sin valor por omision: nunca se inventa una cantidad."""

    if value is None:
        return None

    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise Abort("--monthly-amount debe ser un numero.") from None

    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
        raise Abort("--monthly-amount debe ser mayor que 0 (hasta 2 decimales).")

    return amount


def validate_channel(value):
    if value is None:
        return None

    match = CHANNEL_ID.fullmatch(value.strip())

    if not match:
        raise Abort("--notification-channel debe ser el ID numerico de un canal aprobado (no correos ni webhooks).")

    return f"projects/{ALLOWED_PROJECT}/notificationChannels/{match.group(1)}"


def build_budget(project_number, amount, currency, channel):
    """Cuerpo del presupuesto (REST billingbudgets v1). Sin acciones automaticas: solo notificaciones."""

    units, _, fraction = f"{amount:f}".partition(".")
    specified = {"currencyCode": currency, "units": units}

    if fraction.strip("0"):
        specified["nanos"] = int(fraction.ljust(9, "0")[:9])

    return {
        "displayName": BUDGET_NAME,
        "budgetFilter": {"projects": [f"projects/{project_number}"], "calendarPeriod": "MONTH"},
        "amount": {"specifiedAmount": specified},
        "thresholdRules": [{"thresholdPercent": t, "spendBasis": "CURRENT_SPEND"} for t in THRESHOLDS],
        "notificationsRule": {"monitoringNotificationChannels": [channel], "disableDefaultIamRecipients": False},
    }


def equivalent(existing, project_number):
    """Un presupuesto existente es equivalente si mide este proyecto con los mismos umbrales (o tiene el mismo nombre)."""

    thresholds = sorted(r.get("thresholdPercent") for r in existing.get("thresholdRules", []))
    projects = existing.get("budgetFilter", {}).get("projects", [])

    return existing.get("displayName") == BUDGET_NAME or (
        f"projects/{project_number}" in projects and thresholds == sorted(THRESHOLDS))


# --- API REST de solo lectura / creacion (requests; sin dependencias nuevas) ----------------------------------

class Api:
    def __init__(self, token, session=None):
        import requests

        self.http = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _get(self, url):
        """GET tolerante: devuelve (status, json). Nunca incluye el cuerpo de un error en los mensajes."""

        response = self.http.request("GET", url, headers=self.headers, timeout=30)

        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {}

        return response.status_code, data

    def billing_info(self):
        return self._get(f"https://cloudbilling.googleapis.com/v1/projects/{ALLOWED_PROJECT}/billingInfo")

    def project_number(self):
        status, data = self._get(f"https://cloudresourcemanager.googleapis.com/v1/projects/{ALLOWED_PROJECT}")

        return data.get("projectNumber") if status == 200 else None

    def billing_account(self, account):
        return self._get(f"https://cloudbilling.googleapis.com/v1/{account}")

    def can_manage_budgets(self, account):
        """True si la identidad tiene billing.budgets.create sobre la cuenta (testIamPermissions)."""

        response = self.http.request(
            "POST", f"https://cloudbilling.googleapis.com/v1/{account}:testIamPermissions",
            headers=self.headers, json={"permissions": ["billing.budgets.create", "billing.budgets.list"]}, timeout=30)

        if response.status_code != 200:
            return False

        return set(response.json().get("permissions", [])) >= {"billing.budgets.create", "billing.budgets.list"}

    def budget_api_enabled(self):
        status, data = self._get(f"https://serviceusage.googleapis.com/v1/projects/{ALLOWED_PROJECT}/services/{BUDGET_API}")

        return status == 200 and data.get("state") == "ENABLED"

    def list_budgets(self, account):
        status, data = self._get(f"https://billingbudgets.googleapis.com/v1/{account}/budgets?pageSize=100")

        if status != 200:
            raise Abort(f"No se pudieron listar los presupuestos (HTTP {status}).")

        return data.get("budgets", [])

    def create_budget(self, account, body):
        response = self.http.request("POST", f"https://billingbudgets.googleapis.com/v1/{account}/budgets",
                                     headers=self.headers, json=body, timeout=30)

        if response.status_code >= 400:
            raise Abort(f"No se pudo crear el presupuesto (HTTP {response.status_code}).")

        return response.json()


# --- plan / aplicacion ---------------------------------------------------------------------------------

def gather(api):
    """Hechos de solo lectura. Cada dato desconocido queda como None (nunca se supone)."""

    facts = {"billing_enabled": None, "billing_account": None, "currency": None, "can_manage": None,
             "api_enabled": None, "project_number": None}

    if api is None:
        return facts

    status, info = api.billing_info()

    if status == 200:
        facts["billing_enabled"] = bool(info.get("billingEnabled"))
        name = info.get("billingAccountName") or ""
        facts["billing_account"] = name if name.startswith("billingAccounts/") else None

    facts["project_number"] = api.project_number()
    facts["api_enabled"] = api.budget_api_enabled()

    if facts["billing_account"]:
        status, account = api.billing_account(facts["billing_account"])
        facts["currency"] = account.get("currencyCode") if status == 200 else None
        facts["can_manage"] = api.can_manage_budgets(facts["billing_account"])

    return facts


def blockers(args, facts):
    """Razones por las que `--apply` NO esta permitido (vacio = se puede aplicar)."""

    reasons = []
    account = facts["billing_account"]

    if facts["billing_enabled"] is None:
        reasons.append("no se pudo leer la facturacion del proyecto (sin sesion o sin permiso)")
    elif not facts["billing_enabled"]:
        reasons.append("el proyecto no tiene facturacion habilitada")

    if not account:
        reasons.append("no se pudo resolver la cuenta de facturacion vinculada")
    elif not account.endswith(EXPECTED_BILLING_SUFFIX):
        reasons.append("la cuenta de facturacion vinculada no es la esperada")

    if facts["can_manage"] is not True:
        reasons.append("insufficient Billing permissions (se requiere un rol que permita crear/listar presupuestos)")
    if facts["api_enabled"] is not True:
        reasons.append("Cloud Billing Budget API deshabilitada o no verificable (este script no la habilita)")
    if not facts["currency"]:
        reasons.append("moneda de la cuenta de facturacion no obtenida")
    if not facts["project_number"]:
        reasons.append("numero del proyecto no obtenido")
    if args.amount is None:
        reasons.append("falta --monthly-amount (monto pendiente de aprobacion)")
    if args.channel is None:
        reasons.append("falta --notification-channel (canal pendiente de aprobacion)")
    if args.environment != "production":
        reasons.append("falta --environment production")

    return reasons


def run(args, api, log=print):
    facts = gather(api)
    reasons = blockers(args, facts)

    log(f"Project: {ALLOWED_PROJECT}")
    log(f"Billing account: {mask(facts['billing_account'])}")
    log(f"Budget amount: {args.amount if args.amount is not None else PENDING}")
    log(f"Currency: {facts['currency'] or PENDING}")
    log("Thresholds:" + "".join(f"\n- {int(t * 100)} %" for t in THRESHOLDS))
    log(f"Notification: {args.channel if args.channel else PENDING}")
    log("Scope: gasto TOTAL del proyecto compartido (no es el costo exclusivo de Catalog Manager)")
    log(f"Apply allowed: {'NO' if reasons else 'SI'}")

    for reason in reasons:
        log(f"Reason: {reason}")

    if not args.apply:
        log("Dry-run: no se creo nada.")
        return "DRY_RUN"

    if reasons:
        raise Abort("--apply abortado: " + "; ".join(reasons))

    existing = api.list_budgets(facts["billing_account"])

    if any(equivalent(b, facts["project_number"]) for b in existing):
        log("SKIPPED_EXISTS: ya hay un presupuesto equivalente; no se modifica.")
        return "SKIPPED_EXISTS"

    api.create_budget(facts["billing_account"], build_budget(facts["project_number"], args.amount, facts["currency"], args.channel))
    log("CREATED: presupuesto creado. Verificar en Billing y probar la notificacion.")

    return "CREATED"


def main(argv=None, api=None, identity=check_identity):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--monthly-amount", help="monto mensual APROBADO (sin valor por omision)")
    parser.add_argument("--notification-channel", help="ID del canal de notificacion APROBADO")
    parser.add_argument("--environment", help="obligatorio con --apply: production")
    parser.add_argument("--apply", action="store_true")
    parsed = parser.parse_args(argv)

    try:
        args = argparse.Namespace(amount=parse_amount(parsed.monthly_amount), channel=validate_channel(parsed.notification_channel),
                                  environment=parsed.environment, apply=parsed.apply)
        token = identity(need_token=args.apply)

        if api is None and token:
            api = Api(token)

        run(args, api)
    except Abort as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
