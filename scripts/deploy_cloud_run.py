"""A-26: despliegue SEGURO del backend de Catalog Manager en Cloud Run (hoy NO desplegado; este script no despliega solo).

DRY-RUN por defecto: valida y muestra el plan (sin valores secretos). `--apply` exige TODO: identidad bdccenter; proyecto,
servicio y runtime SA fijos (nada arbitrario); region explicita; imagen INMUTABLE por digest de Artifact Registry
(`...@sha256:`; nunca `:latest`, tags ni `--source`); ENVIRONMENT=production; max instances explicito y acotado;
CORS https; versiones de secretos explicitas (A-27); y, leyendo permisos reales, `actAs` sobre la runtime SA y una SA sin
llaves descargables. La runtime SA nunca es la cuenta de Compute por defecto. Development esta bloqueado (A-21).

    python scripts/deploy_cloud_run.py --region <R>                                   # dry-run con la propuesta provisional
    python scripts/deploy_cloud_run.py --region <R> --image <REPO>@sha256:<digest> --max-instances <N> \\
        --cors-origins https://<frontend> --allowed-email-domains <d> --super-admin-emails <e> \\
        --ftp-user-secret-version <V> --ftp-password-secret-version <V> --environment production --apply
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from urllib.parse import quote

ACCOUNT = "bdccenter@grupogranauto.mx"
ALLOWED_PROJECT = "base-maestra-gn"
RUNTIME_SA = "catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com"
PROD_SERVICE = "catalog-manager-api-prod"
DEV_SERVICE = "catalog-manager-api-dev"                # reconocido solo para BLOQUEARLO (A-21: sin proyecto DEV)
ALLOWED_SERVICES = (PROD_SERVICE,)
FORBIDDEN_SA = re.compile(r"-compute@developer\.gserviceaccount\.com$|@appspot\.gserviceaccount\.com$")
ALLOWED_SECRETS = ("ftp-user", "ftp-password")          # nunca otros secretos del proyecto
SECRET_BINDINGS = {"FTP_USER": "ftp-user", "FTP_PASSWORD": "ftp-password"}       # variable de entorno -> secreto
SECRET_VERSION = re.compile(r"[1-9]\d{0,5}")
PROD_FTP_HOST = "svgs422.serverneubox.com.mx"
# Ajustes de produccion que se ENVIAN de forma explicita (no se depende de los valores por defecto). No hay opcion de linea de comandos para
# cambiarlos: pasar a GCS (A-34) o activar la revocacion (A-31) exige cambiar este codigo, con sus precondiciones, y una revision.
IMAGE_STORAGE_BACKEND = "ftps"
TOKEN_REVOCATION_CHECK = "off"           # "enforce" solo con roles/firebaseauth.viewer concedido a la runtime SA (A-31); si no, todo acceso daria 503
PROJECT_NUMBER = "573195873234"
FRONTEND_SERVICE = "catalog-manager-web-prod"

IMAGE_DIGEST = re.compile(
    r"(?P<location>[a-z0-9-]+)-docker\.pkg\.dev/" + ALLOWED_PROJECT + r"/(?P<repo>[a-z0-9-]+)/(?P<name>[a-z0-9._/-]+)@sha256:(?P<digest>[0-9a-f]{64})")
REGION = re.compile(r"[a-z]+-[a-z]+[0-9]+")

# Valores PROVISIONALES (sin trafico real; docs/cloud-run-seguridad.md justifica cada uno)
PROVISIONAL = {"max_instances": 3, "min_instances": 0, "concurrency": 10, "timeout": 300, "cpu": "1", "memory": "1Gi", "proxy_hops": 1}
MAX_INSTANCES_RANGE = (1, 10)
CONCURRENCY_RANGE = (1, 40)
TIMEOUT_RANGE = (30, 600)
PENDING = "PENDIENTE"


class Abort(Exception):
    pass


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


# --- validaciones puras ---------------------------------------------------------------------------------

def validate_service(name):
    if name == DEV_SERVICE:
        raise Abort("development esta BLOQUEADO: no existe un proyecto DEV dedicado (A-21); base-maestra-gn no es DEV.")
    if name not in ALLOWED_SERVICES:
        raise Abort(f"Servicio no permitido: {name!r}. Solo {', '.join(ALLOWED_SERVICES)}.")

    return name


def validate_region(region):
    if not region or not REGION.fullmatch(region):
        raise Abort("--region es obligatoria (p. ej. us-central1; no se asume ninguna).")

    return region


def validate_runtime_sa(sa):
    if FORBIDDEN_SA.search(sa or ""):
        raise Abort("La runtime SA no puede ser la cuenta de Compute por defecto ni la de App Engine.")
    if sa != RUNTIME_SA:
        raise Abort(f"La runtime SA debe ser {RUNTIME_SA}.")

    return sa


def validate_image(image, location=None):
    match = IMAGE_DIGEST.fullmatch(image or "")

    if not match:
        raise Abort("La imagen debe ser de Artifact Registry de base-maestra-gn y venir por digest "
                    "(<repo>@sha256:<64 hex>); se rechazan :latest, tags y --source.")
    if location and match.group("location") != location:
        raise Abort("La imagen debe estar en la misma region que el servicio.")

    return match


def validate_range(name, value, bounds):
    low, high = bounds

    if value is None or isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Abort(f"{name} debe ser un entero entre {low} y {high} (0 o 'sin limite' no se admite).")

    return value


def validate_cors(origins):
    values = [o.strip().rstrip("/") for o in (origins or "").split(",") if o.strip()]

    if not values:
        raise Abort("--cors-origins es obligatorio en produccion (URL https del frontend).")

    for origin in values:
        if not re.fullmatch(r"https://[a-z0-9.-]+(:\d+)?", origin) or re.search(r"localhost|127\.0\.0\.1|\*|\.invalid", origin):
            raise Abort(f"Origen CORS no valido para produccion: {origin}")

    return values


def validate_secret_version(label, value):
    """Version NUMERICA fija (A-27): nunca el alias mutable `latest` ni una ruta completa."""

    if value is None:
        return None
    if not SECRET_VERSION.fullmatch(str(value)):
        raise Abort(f"{label} debe ser un numero de version fijo (no 'latest', A-27).")

    return str(value)


def validate_secret_name(name):
    """Allowlist cerrada: solo ftp-user y ftp-password (jamas otro secreto del proyecto)."""

    if name not in ALLOWED_SECRETS:
        raise Abort(f"Secreto no permitido para Catalog Manager: {name!r}. Solo {', '.join(ALLOWED_SECRETS)}.")

    return name


def secret_version_problem(secret, version, state):
    """Motivo por el que una version no sirve (None = sirve). Solo usa METADATA: `state` viene de Secret Manager."""

    if version is None:
        return f"falta la version fija de {secret}"
    if state is None:
        return f"la version {version} de {secret} no existe o no es verificable"
    if state != "ENABLED":
        return f"la version {version} de {secret} esta {state}: solo se despliegan versiones ENABLED"

    return None


def planned_url(service, region):
    """URL determinista de un servicio de Cloud Run (`https://<servicio>-<numero de proyecto>.<region>.run.app`). Es una PLANEADA:
    la URL real la devuelve Cloud Run (`status.url`) y debe coincidir con CORS_ORIGINS antes de exponer el frontend."""

    return f"https://{service}-{PROJECT_NUMBER}.{region}.run.app"


def build_plan(a):
    """Plan completo y validado a partir de los argumentos (objeto con atributos). Lanza Abort ante cualquier incumplimiento
    que NO dependa de lo que se pueda leer de GCP. Sin valores secretos."""

    service = validate_service(a.service)
    region = validate_region(a.region)

    plan = {
        "project": ALLOWED_PROJECT, "region": region, "service": service, "runtime_sa": validate_runtime_sa(RUNTIME_SA),
        "environment": "production", "ingress": "all", "invoker": "public (allUsers) solo con --allow-public-invoker; la API exige JWT",
        "secrets": {"FTP_USER": "ftp-user", "FTP_PASSWORD": "ftp-password"},
        "min_instances": PROVISIONAL["min_instances"] if a.min_instances is None else a.min_instances,
        "concurrency": PROVISIONAL["concurrency"] if a.concurrency is None else a.concurrency,
        "timeout": PROVISIONAL["timeout"] if a.timeout is None else a.timeout,
        "cpu": PROVISIONAL["cpu"], "memory": PROVISIONAL["memory"], "proxy_hops": PROVISIONAL["proxy_hops"],
        "max_instances": a.max_instances, "image": a.image,
    }

    if a.max_instances is not None:
        validate_range("--max-instances", a.max_instances, MAX_INSTANCES_RANGE)
    if plan["min_instances"] > (a.max_instances or MAX_INSTANCES_RANGE[1]) or plan["min_instances"] < 0:
        raise Abort("--min-instances no puede superar --max-instances ni ser negativo.")

    validate_range("--concurrency", plan["concurrency"], CONCURRENCY_RANGE)
    validate_range("--timeout", plan["timeout"], TIMEOUT_RANGE)

    if a.image:
        validate_image(a.image, region)

    return plan


def apply_requirements(a, plan):
    """Lo que `--apply` exige ademas del plan (monto de parametros explicitos). Devuelve la lista de faltantes."""

    missing = []

    if a.environment != "production":
        missing.append("--environment production")
    if not a.image:
        missing.append("--image (por digest)")
    if plan["max_instances"] is None:
        missing.append("--max-instances (explicito)")
    if not a.cors_origins:
        missing.append("--cors-origins")
    if not a.allowed_email_domains:
        missing.append("--allowed-email-domains")
    if not a.super_admin_emails:
        missing.append("--super-admin-emails")
    if a.ftp_user_secret_version is None or a.ftp_password_secret_version is None:
        missing.append("--ftp-user-secret-version y --ftp-password-secret-version (versiones fijas, A-27)")

    return missing


def secret_versions(a):
    """{secreto: version numerica} pedido para el despliegue (None si falta)."""

    return {"ftp-user": a.ftp_user_secret_version, "ftp-password": a.ftp_password_secret_version}


def env_vars(a, plan):
    """Variables NO secretas del servicio (los secretos van por Secret Manager)."""

    return {
        "ENVIRONMENT": "production",
        "GOOGLE_CLOUD_PROJECT": ALLOWED_PROJECT,
        "CATALOG_MANAGER_DATASET": "catalog_manager",
        "FTP_HOST": PROD_FTP_HOST,
        "FTP_PORT": "21",
        "FTP_SECURITY": "tls",
        "IMAGE_STORAGE_BACKEND": IMAGE_STORAGE_BACKEND,
        "TOKEN_REVOCATION_CHECK": TOKEN_REVOCATION_CHECK,
        "CORS_ORIGINS": ",".join(validate_cors(a.cors_origins)) if a.cors_origins else PENDING,
        "ALLOWED_EMAIL_DOMAINS": a.allowed_email_domains or PENDING,
        "SUPER_ADMIN_EMAILS": a.super_admin_emails or PENDING,
        "RATE_LIMIT_TRUSTED_PROXY_HOPS": str(plan["proxy_hops"]),
    }


def build_command(a, plan, service_exists=False):
    """Argumentos de `gcloud run deploy` (lista, sin shell). Nunca `--source`, nunca valores secretos."""

    env = env_vars(a, plan)
    # Separador "|" (^|^): los valores llevan "@" (correos), "," (listas) y ":" (URLs); "@" como separador partiria SUPER_ADMIN_EMAILS.
    pairs = "|".join(f"{k}={v}" for k, v in env.items())
    versions = secret_versions(a)
    secrets = ",".join(f"{var}={validate_secret_name(secret)}:{versions[secret]}" for var, secret in SECRET_BINDINGS.items())

    command = [
        "gcloud", "run", "deploy", plan["service"], "--project", ALLOWED_PROJECT, "--region", plan["region"],
        "--image", plan["image"], "--service-account", plan["runtime_sa"], "--ingress", "all", "--no-allow-unauthenticated",
        "--max-instances", str(plan["max_instances"]), "--min-instances", str(plan["min_instances"]),
        "--concurrency", str(plan["concurrency"]), "--timeout", f"{plan['timeout']}s", "--cpu", plan["cpu"], "--memory", plan["memory"],
        "--set-env-vars", f"^|^{pairs}", "--set-secrets", secrets,
        "--startup-probe", "httpGet.path=/health,httpGet.port=8080,periodSeconds=5,failureThreshold=6",
        "--labels", "application=catalog-manager,environment=production",
    ]

    if service_exists:
        command.append("--no-traffic")                     # QA de la revision antes de moverle trafico

    return command


# --- API REST de solo lectura -------------------------------------------------------------------------------

class Api:
    def __init__(self, token, session=None):
        import requests

        self.http = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _request(self, method, url, **kwargs):
        response = self.http.request(method, url, headers=self.headers, timeout=30, **kwargs)

        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {}

        return response.status_code, data

    def runtime_sa(self):
        status, data = self._request("GET", f"https://iam.googleapis.com/v1/projects/{ALLOWED_PROJECT}/serviceAccounts/{RUNTIME_SA}")

        if status != 200:
            return None

        status, keys = self._request("GET", f"https://iam.googleapis.com/v1/projects/{ALLOWED_PROJECT}/serviceAccounts/{RUNTIME_SA}/keys?keyTypes=USER_MANAGED")

        return {"exists": True, "disabled": bool(data.get("disabled")), "user_keys": len(keys.get("keys", [])) if status == 200 else None}

    def can_act_as(self):
        status, data = self._request("POST", f"https://iam.googleapis.com/v1/projects/{ALLOWED_PROJECT}/serviceAccounts/{RUNTIME_SA}:testIamPermissions",
                                     json={"permissions": ["iam.serviceAccounts.actAs"]})

        return status == 200 and "iam.serviceAccounts.actAs" in data.get("permissions", [])

    def project_permissions(self):
        wanted = ["run.services.create", "run.services.update", "run.services.setIamPolicy"]
        status, data = self._request("POST", f"https://cloudresourcemanager.googleapis.com/v1/projects/{ALLOWED_PROJECT}:testIamPermissions",
                                     json={"permissions": wanted})

        return set(data.get("permissions", [])) if status == 200 else set()

    def service(self, region, name):
        status, data = self._request("GET", f"https://run.googleapis.com/v2/projects/{ALLOWED_PROJECT}/locations/{region}/services/{name}")

        return data if status == 200 else None

    def secret_version_state(self, secret, version):
        """Estado (ENABLED / DISABLED / DESTROYED) de una version, o None si no existe. SOLO metadata:
        nunca se llama al endpoint que devuelve el valor, asi que el secreto no sale de Secret Manager."""

        status, data = self._request(
            "GET", f"https://secretmanager.googleapis.com/v1/projects/{ALLOWED_PROJECT}/secrets/{validate_secret_name(secret)}/versions/{version}")

        return data.get("state") if status == 200 else None

    def image_exists(self, image):
        match = IMAGE_DIGEST.fullmatch(image)
        resource = quote(f"{match.group('name')}@sha256:{match.group('digest')}", safe="")
        status, _ = self._request("GET", f"https://artifactregistry.googleapis.com/v1/projects/{ALLOWED_PROJECT}/locations/{match.group('location')}"
                                         f"/repositories/{match.group('repo')}/dockerImages/{resource}")

        return status == 200


def gather(api, a, plan):
    facts = {"sa": None, "act_as": None, "permissions": None, "service": None, "image": None, "secrets": {}}

    if api is None:
        return facts

    for secret, version in secret_versions(a).items():
        if version is not None:
            facts["secrets"][secret] = api.secret_version_state(secret, version)

    facts["sa"] = api.runtime_sa()
    facts["act_as"] = api.can_act_as()
    facts["permissions"] = api.project_permissions()
    facts["service"] = api.service(plan["region"], plan["service"])

    if plan["image"]:
        facts["image"] = api.image_exists(plan["image"])

    return facts


def api_available(facts):
    """Hay sesion y se pudieron leer hechos de GCP (sin ella, la metadata de secretos es 'desconocida')."""

    return facts["sa"] is not None or facts["act_as"] is not None


def blockers(a, plan, facts):
    reasons = [f"falta {item}" for item in apply_requirements(a, plan)]
    sa = facts["sa"]

    if sa is None:
        reasons.append("la runtime SA no se pudo verificar (sin sesion o no existe)")
    else:
        if sa["disabled"]:
            reasons.append("la runtime SA esta deshabilitada")
        if sa["user_keys"] != 0:
            reasons.append("la runtime SA debe tener 0 llaves USER_MANAGED")

    if facts["act_as"] is not True:
        reasons.append("bdccenter no puede actuar como la runtime SA (iam.serviceAccounts.actAs): deployment BLOQUEADO")
    if facts["permissions"] is None or not {"run.services.create", "run.services.update"} <= facts["permissions"]:
        reasons.append("bdccenter no puede crear/actualizar servicios de Cloud Run")
    if getattr(a, "allow_public_invoker", False) and "run.services.setIamPolicy" not in (facts["permissions"] or set()):
        reasons.append("bdccenter no puede modificar el IAM del servicio (invoker publico)")
    for secret, version in secret_versions(a).items():
        if version is not None and api_available(facts):
            problem = secret_version_problem(secret, version, facts["secrets"].get(secret))

            if problem:
                reasons.append(problem)

    if plan["image"] and facts["image"] is not True:
        reasons.append("la imagen por digest no existe en Artifact Registry (o no es verificable)")

    service = facts["service"]

    if service:
        current_sa = (service.get("template") or {}).get("serviceAccount", "")

        if current_sa != RUNTIME_SA:
            reasons.append("el servicio ya existe con otra service account: no se sobrescribe")

    return reasons


def run(a, api, executor=None, log=print):
    plan = build_plan(a)
    facts = gather(api, a, plan)
    reasons = blockers(a, plan, facts)
    env = env_vars(a, plan)

    log("Cloud Run Catalog Manager (A-26) - NO DESPLEGADO hoy")
    for key in ("project", "region", "service", "runtime_sa", "environment", "ingress", "invoker"):
        log(f"{key}: {plan[key]}")
    log(f"PLANNED_FRONTEND_ORIGIN: {planned_url(FRONTEND_SERVICE, plan['region'])} (calculada; confirmar con status.url real antes de exponer; sin comodines)")
    log(f"PLANNED_BACKEND_URL: {planned_url(plan['service'], plan['region'])} (calculada; el frontend debe usar status.url real)")
    log(f"image: {plan['image'] or PENDING + ' (digest inmutable de Artifact Registry)'}")
    log(f"max instances: {plan['max_instances'] if plan['max_instances'] is not None else PENDING + ' (propuesta provisional: ' + str(PROVISIONAL['max_instances']) + ')'}")
    log(f"min instances: {plan['min_instances']} | concurrency: {plan['concurrency']} | timeout: {plan['timeout']}s | cpu: {plan['cpu']} | memory: {plan['memory']} (provisionales)")
    log(f"proxy hops de confianza: {plan['proxy_hops']} (PROVISIONAL: validar en Cloud Run real)")
    log("Secrets (Secret Manager; solo metadata, versiones fijas A-27):")

    for var, secret in SECRET_BINDINGS.items():
        version = secret_versions(a)[secret]
        state = facts["secrets"].get(secret) if version is not None else None
        known = api_available(facts) and version is not None

        log(f"  {secret} -> {var}: version {version if version is not None else PENDING}"
            + (f" | exists: {'yes' if state else 'no'} | enabled: {'yes' if state == 'ENABLED' else 'no'}" + (f" ({state})" if state and state != 'ENABLED' else "")
               if known else " | exists: unknown (sin sesion o version pendiente)")
            + " | payload accessed: no")

    log("env no secretas: " + ", ".join(k for k in env))
    log(f"Apply allowed: {'NO' if reasons else 'SI'}")

    for reason in reasons:
        log(f"Reason: {reason}")

    if not a.apply:
        log("Dry-run: no se despliega nada.")
        return "DRY_RUN"

    if reasons:
        raise Abort("--apply abortado: " + "; ".join(reasons))

    command = build_command(a, plan, service_exists=bool(facts["service"]))
    (executor or subprocess.run)(command, check=True)
    log("Revision creada. Verificar (describe), hacer QA sin trafico y luego mover trafico. Ver docs/cloud-run-seguridad.md")

    return "DEPLOYED"


def main(argv=None, api=None, identity=check_identity, executor=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--service", default=PROD_SERVICE)
    p.add_argument("--region")
    p.add_argument("--image")
    p.add_argument("--max-instances", type=int)
    p.add_argument("--min-instances", type=int)
    p.add_argument("--concurrency", type=int)
    p.add_argument("--timeout", type=int)
    p.add_argument("--cors-origins")
    p.add_argument("--allowed-email-domains")
    p.add_argument("--super-admin-emails")
    p.add_argument("--ftp-user-secret-version")
    p.add_argument("--ftp-password-secret-version")
    p.add_argument("--allow-public-invoker", action="store_true", help="IAM allUsers->run.invoker del servicio (decision explicita)")
    p.add_argument("--environment", help="obligatorio con --apply: production")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args(argv)

    try:
        a.ftp_user_secret_version = validate_secret_version("--ftp-user-secret-version", a.ftp_user_secret_version)
        a.ftp_password_secret_version = validate_secret_version("--ftp-password-secret-version", a.ftp_password_secret_version)
        token = identity(need_token=a.apply)

        if api is None and token:
            api = Api(token)

        run(a, api, executor)
    except Abort as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
