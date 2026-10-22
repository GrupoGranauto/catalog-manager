"""A-22: reglas de seguridad de los workflows de GitHub Actions (PyYAML; sin servicios externos).

    python scripts/check_workflows.py [directorio]     # por defecto .github/workflows

Falla (codigo 1) y lista cada incumplimiento. Reglas (ver docs/ci-cd.md):
  1. el YAML es valido y hay al menos un workflow;
  2. nunca `pull_request_target`;
  3. `permissions` explicito a nivel de workflow, sin `write-all`, y sin `contents/packages/id-token: write`
     (hoy ningun job los necesita; cuando haya WIF se agregara `id-token: write` solo al job de despliegue);
  4. ningun secreto salvo GITHUB_TOKEN; ninguna autenticacion por llave JSON;
  5. sin `continue-on-error: true`, `|| true`, `curl|bash` ni `npm install`;
  6. solo actions de `actions/` (oficiales), con version fija (nunca `@main`/`@master`/`@latest`);
  7. CI (ci.yml): solo pull_request / push a main / workflow_call; sin ENVIRONMENT=production;
  8. despliegue (deploy.yml): solo `workflow_dispatch` con ambiente `choice`; sin entradas libres de proyecto / cuenta /
     servicio; production exige refs/heads/main; development bloqueado; sin comandos de despliegue reales.
"""

import os
import re
import sys

import yaml

ALLOWED_ACTION_OWNERS = ("actions/",)
FLOATING_REFS = {"main", "master", "latest", "head"}
DEPLOY_COMMANDS = re.compile(
    r"gcloud\s+run\s+(deploy|services\s+update)|gcloud\s+(artifacts|functions|app)\s+|gcloud\s+secrets|docker\s+push|"
    r"firebase\s+deploy|gcloud\s+builds\s+submit|kubectl\s+(apply|set)"
)
JSON_KEY_MARKERS = re.compile(
    r"credentials_json|GOOGLE_APPLICATION_CREDENTIALS|GCP_CREDENTIALS|service_account_key|SA_KEY|base64\s+(-d|--decode)",
    re.IGNORECASE,
)
FREE_INPUT_NAMES = re.compile(r"project|service|account|region|image|digest|cluster|registry|secret", re.IGNORECASE)


def triggers(doc):
    # PyYAML interpreta la clave `on` como booleano True.
    on = doc.get("on", doc.get(True))

    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return {name: None for name in on}

    return on or {}


def iter_steps(doc):
    for job_name, job in (doc.get("jobs") or {}).items():
        for step in (job.get("steps") or []):
            yield job_name, step


def check_document(name, text, doc):
    problems = []
    on = triggers(doc)

    def bad(message):
        problems.append(f"{name}: {message}")

    if "pull_request_target" in on:
        bad("usa pull_request_target (ejecuta codigo de PR con el contexto del repositorio)")

    permissions = doc.get("permissions")

    if permissions is None:
        bad("falta `permissions` a nivel de workflow (minimo privilegio)")
    elif isinstance(permissions, str):
        bad(f"permissions '{permissions}' demasiado amplio")
    else:
        for scope, level in permissions.items():
            if level == "write":
                bad(f"permissions: {scope}: write no esta permitido")

    for job_name, job in (doc.get("jobs") or {}).items():
        job_permissions = job.get("permissions")

        if isinstance(job_permissions, str) or (isinstance(job_permissions, dict) and "write" in job_permissions.values()):
            bad(f"el job '{job_name}' declara permisos de escritura / amplios")

    for secret in re.findall(r"secrets\.([A-Za-z0-9_]+)", text):
        if secret != "GITHUB_TOKEN":
            bad(f"usa el secreto '{secret}' (solo se admite GITHUB_TOKEN)")

    if JSON_KEY_MARKERS.search(text):
        bad("autenticacion por llave JSON de cuenta de servicio (usar OIDC / Workload Identity Federation)")

    if re.search(r"continue-on-error:\s*true", text):
        bad("continue-on-error: true oculta fallos")
    if re.search(r"\|\|\s*true\b", text):
        bad("`|| true` oculta fallos")
    if re.search(r"curl[^\n|]*\|\s*(sudo\s+)?(ba)?sh", text) or re.search(r"wget[^\n|]*\|\s*(sudo\s+)?(ba)?sh", text):
        bad("curl | bash (instalacion sin verificar)")
    if re.search(r"\bnpm\s+install\b", text):
        bad("npm install (usar npm ci con el lockfile)")

    for job_name, step in iter_steps(doc):
        uses = step.get("uses")

        if uses and not uses.startswith("./"):
            action, _, ref = uses.partition("@")

            if not action.startswith(ALLOWED_ACTION_OWNERS):
                bad(f"action no permitida: {uses}")
            if not ref or ref.lower() in FLOATING_REFS:
                bad(f"action sin version fija: {uses}")

    for job_name, job in (doc.get("jobs") or {}).items():
        uses = job.get("uses")

        if uses and not uses.startswith("./.github/workflows/"):
            bad(f"el job '{job_name}' llama a un workflow externo: {uses}")

    return problems


def check_ci(name, text, doc):
    problems = []
    on = triggers(doc)
    extra = set(on) - {"pull_request", "push", "workflow_call"}

    if extra:
        problems.append(f"{name}: disparadores no permitidos en CI: {sorted(extra)}")

    push = on.get("push") or {}

    if "push" in on and (push.get("branches") != ["main"]):
        problems.append(f"{name}: push solo debe ejecutarse en main")

    if re.search(r"ENVIRONMENT:\s*[\"']?production", text, re.IGNORECASE):
        problems.append(f"{name}: el CI no puede correr como ENVIRONMENT=production")

    concurrency = doc.get("concurrency") or {}

    if "cancel-in-progress" not in concurrency:
        problems.append(f"{name}: falta `concurrency` con cancelacion solo para PR")
    elif "pull_request" not in str(concurrency.get("cancel-in-progress")):
        problems.append(f"{name}: cancel-in-progress debe limitarse a pull_request")

    if DEPLOY_COMMANDS.search(text):
        problems.append(f"{name}: el CI no puede contener comandos de despliegue / publicacion")

    return problems


def check_deploy(name, text, doc):
    problems = []
    on = triggers(doc)

    if set(on) != {"workflow_dispatch"}:
        problems.append(f"{name}: el despliegue solo puede dispararse con workflow_dispatch (hay {sorted(on)})")

    inputs = (on.get("workflow_dispatch") or {}).get("inputs") or {}

    for input_name, spec in inputs.items():
        if FREE_INPUT_NAMES.search(input_name):
            problems.append(f"{name}: entrada libre no permitida: {input_name}")
        if spec.get("type") != "choice":
            problems.append(f"{name}: la entrada '{input_name}' debe ser de tipo choice")

    if "environment" not in inputs:
        problems.append(f"{name}: falta la entrada `environment`")
    elif set(inputs["environment"].get("options") or []) != {"development", "production"}:
        problems.append(f"{name}: environment solo admite development y production")

    if "refs/heads/main" not in text:
        problems.append(f"{name}: production debe exigir refs/heads/main")
    development_branch = text.split("development)", 1)[1].split(";;", 1)[0] if "development)" in text else ""

    if "exit 1" not in development_branch:
        problems.append(f"{name}: development debe quedar bloqueado (fail-closed) mientras no exista infraestructura DEV")
    if not re.search(r"vars\.GCP_WORKLOAD_IDENTITY_PROVIDER", text) or not re.search(r"vars\.GCP_DEPLOY_SERVICE_ACCOUNT", text):
        problems.append(f"{name}: debe exigir WIF y cuenta de despliegue (variables, no secretos)")
    if DEPLOY_COMMANDS.search(text):
        problems.append(f"{name}: contiene comandos de despliegue reales (A-26 pendiente)")
    if re.search(r"id-token", text):
        problems.append(f"{name}: id-token solo debe agregarse al job de despliegue cuando exista WIF (A-26)")
    if re.search(r"cancel-in-progress:\s*true", text):
        problems.append(f"{name}: un despliegue nunca se cancela por otro (cancel-in-progress: false)")

    ci_jobs = [job for job in (doc.get("jobs") or {}).values() if job.get("uses") == "./.github/workflows/ci.yml"]

    if not ci_jobs:
        problems.append(f"{name}: el despliegue debe ejecutar el CI del mismo commit")

    return problems


def check_directory(directory):
    problems = []
    files = sorted(f for f in os.listdir(directory) if f.endswith((".yml", ".yaml"))) if os.path.isdir(directory) else []

    if not files:
        return [f"{directory}: no hay workflows"]

    for filename in files:
        with open(os.path.join(directory, filename), encoding="utf-8") as handle:
            text = handle.read()

        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as error:
            problems.append(f"{filename}: YAML invalido ({error.__class__.__name__})")
            continue

        if not isinstance(doc, dict) or not doc.get("jobs"):
            problems.append(f"{filename}: no es un workflow valido")
            continue

        problems.extend(check_document(filename, text, doc))

        if filename in ("ci.yml", "ci.yaml"):
            problems.extend(check_ci(filename, text, doc))
        elif filename.startswith("deploy"):
            problems.extend(check_deploy(filename, text, doc))
        else:
            problems.append(f"{filename}: workflow sin reglas definidas (agregarlo a scripts/check_workflows.py)")

    return problems


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    problems = check_directory(argv[0] if argv else ".github/workflows")

    for problem in problems:
        print(f"WORKFLOW: {problem}")

    if problems:
        return 1

    print("Workflows: sin incumplimientos.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
