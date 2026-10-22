"""A-36: revision trimestral de IAM de Catalog Manager. SOLO LECTURA: inventario -> evidencia -> hallazgos. No corrige nada.

    python scripts/quarterly_iam_review.py --out docs/iam-reviews/AAAA-Qn.json                       # nueva revision
    python scripts/quarterly_iam_review.py --out nueva.json --compare docs/iam-reviews/anterior.json  # y compara con la anterior

Garantias (con pruebas):
  - cuenta unica `bdccenter@grupogranauto.mx`; proyectos solo de una lista cerrada (los de Catalog Manager); no es un enumerador generico de GCP;
  - solo ejecuta comandos de LECTURA de una lista cerrada (get-iam-policy, list, show, SELECT); rechaza cualquier verbo de escritura; no habilita APIs;
    no tiene `--apply`, `--fix`, `--delete`, `--remove`, `--grant` ni `--revoke`;
  - un 403 / PERMISSION_DENIED es `NO_VERIFICABLE`, nunca «sin hallazgos»;
  - el resultado es un resumen SANITIZADO: personas enmascaradas (`ab***@dominio`), cuentas de servicio tecnicas exactas, sin tokens, llaves ni volcados crudos.

Limites: no ve el IAM de la organizacion ni de Google Workspace (se declara `NO_VERIFICABLE`); un resumen de proyecto no es una auditoria org-wide.
Ver docs/revision-trimestral-iam.md.
"""

import argparse
import datetime
import hashlib
import json
import re
import shutil
import subprocess
import sys

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
RUNTIME_SA = "catalog-manager-api@base-maestra-gn.iam.gserviceaccount.com"
SCHEMA_VERSION = 1

# Proyectos de datos de Catalog Manager (organizaciones.proyecto_bigquery, A-33). Lista CERRADA: un proyecto nuevo en la tabla se reporta como hallazgo.
ALLOWED_PROJECTS = (
    "base-maestra-gn", "base-maestra-delbravo", "gasme-bi", "base-maestra-huerpel",
    "base-maestra-mena", "base-maestra-sado", "base-maestra-sierra",
)
ORGANIZATION = "754725890456"                          # visible solo con permisos de organizacion (A-12)
DATASETS = (                                          # (proyecto, dataset): datos de catalogos, metadatos, respaldos y DEV
    ("base-maestra-gn", "catalog_manager"), ("base-maestra-gn", "catalog_manager_backups"), ("base-maestra-gn", "catalog_manager_dev"),
    ("base-maestra-gn", "raw_catalogos"), ("base-maestra-gn", "raw_catalogos_dev"),
    ("base-maestra-delbravo", "raw_catalogos"), ("gasme-bi", "raw_catalogos"), ("base-maestra-huerpel", "raw_catalogos"),
    ("base-maestra-mena", "raw_catalogos"), ("base-maestra-sado", "raw_catalogos"), ("base-maestra-sierra", "raw_catalogos"),
)

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
STATUSES = ("OPEN", "ACCEPTED", "BLOCKED", "RESOLVED")
NOT_VERIFIABLE = "NO_VERIFICABLE"

BROAD_ROLES = {"roles/owner": "HIGH", "roles/editor": "HIGH", "roles/iam.serviceAccountTokenCreator": "HIGH",
               "roles/iam.serviceAccountUser": "HIGH", "roles/iam.serviceAccountAdmin": "HIGH", "roles/iam.securityAdmin": "HIGH",
               "roles/resourcemanager.organizationAdmin": "HIGH", "roles/secretmanager.admin": "HIGH",
               "roles/bigquery.admin": "MEDIUM", "roles/storage.admin": "MEDIUM", "roles/run.admin": "MEDIUM",
               "roles/logging.admin": "MEDIUM", "roles/cloudfunctions.admin": "MEDIUM"}
RUNTIME_ALLOWED_PROJECT_ROLES = {"roles/bigquery.jobUser", "roles/secretmanager.secretAccessor"}
PUBLIC_PRINCIPALS = ("allUsers", "allAuthenticatedUsers")

# --- comandos de lectura (lista cerrada) -------------------------------------------------------------------------
READ_ONLY_GCLOUD = {
    ("projects", "get-iam-policy"), ("iam", "service-accounts", "list"), ("iam", "service-accounts", "keys", "list"),
    ("iam", "service-accounts", "get-iam-policy"), ("secrets", "list"), ("secrets", "get-iam-policy"),
    ("run", "services", "list"), ("run", "services", "get-iam-policy"), ("storage", "buckets", "list"),
    ("logging", "sinks", "list"), ("logging", "buckets", "list"), ("organizations", "get-iam-policy"),
    ("iam", "workload-identity-pools", "list"), ("iam", "roles", "list"),
}
READ_ONLY_BQ = {"show", "query"}
FORBIDDEN_TOKENS = re.compile(
    r"(add-iam-policy-binding|remove-iam-policy-binding|set-iam-policy|setiampolicy|create|delete|update|patch|enable|disable|undelete|"
    r"import|insert|drop|alter|grant|revoke|--apply|--fix)", re.IGNORECASE)


class Abort(Exception):
    pass


class Result:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def assert_read_only(argv):
    """Rechaza todo lo que no sea una lectura conocida. Es el unico punto por el que sale un comando."""

    tool = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    words = [a for a in argv[1:] if not a.startswith("-")]

    if tool.startswith("gcloud"):
        prefix = next((p for p in READ_ONLY_GCLOUD if tuple(words[:len(p)]) == p), None)
        if prefix is None:
            raise Abort(f"Comando no permitido (no es una lectura conocida): {' '.join(words[:4])}")
        if any(FORBIDDEN_TOKENS.search(w) for w in words[:len(prefix)]):
            raise Abort("Comando de escritura rechazado.")
    elif tool.startswith("bq"):
        if not words or words[0] not in READ_ONLY_BQ:
            raise Abort("Comando bq no permitido.")
        if words[0] == "query" and (len(words) < 2 or not re.match(r"\s*select\b", words[-1], re.IGNORECASE) or re.search(r";\s*\S", words[-1])):
            raise Abort("Solo se admiten consultas SELECT de una sentencia.")
    else:
        raise Abort("Herramienta no permitida.")

    if any(a.startswith(("--apply", "--fix", "--delete", "--remove", "--grant", "--revoke")) for a in argv[1:]):
        raise Abort("Opcion de escritura rechazada.")


def subprocess_runner(argv):
    assert_read_only(argv)
    completed = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)

    return Result(completed.returncode, completed.stdout, completed.stderr)


def is_denied(result):
    text = (result.stderr or "") + (result.stdout or "")

    return result.returncode != 0 and bool(re.search(r"PERMISSION_DENIED|403|Forbidden|does not have|not have permission|Access Denied", text, re.IGNORECASE))


# --- sanitizacion ------------------------------------------------------------------------------------------------

def mask_principal(member):
    """Personas y grupos enmascarados; cuentas de servicio tecnicas, agentes y publicos exactos."""

    kind, _, value = member.partition(":")

    if member in PUBLIC_PRINCIPALS or kind == "serviceAccount":
        return member

    if kind in ("user", "group", "deleted"):
        inner_kind = kind
        if kind == "deleted":
            inner_kind, _, value = value.partition(":")
            value = value.split("?")[0]
        if "@" in value:
            local, _, domain = value.partition("@")
            return f"{kind}:{inner_kind + ':' if kind == 'deleted' else ''}{local[:2]}***@{domain}"

    return member


def is_human(member):
    return member.startswith(("user:", "group:", "deleted:user"))


def condition_text(binding):
    cond = binding.get("condition") or {}

    return {"title": cond.get("title", ""), "expression": cond.get("expression", "")} if cond else None


def condition_id(cond):
    return "-" if not cond else (cond["title"] or "sin-titulo") + "#" + hashlib.sha256(cond["expression"].encode()).hexdigest()[:8]


def evaluate_secret_condition(cond, secret_name, project_number):
    """True/False si la condicion es evaluable (solo startsWith sobre resource.name); None si no se puede decidir."""

    if not cond:
        return True

    match = re.fullmatch(r'\s*resource\.name\.startsWith\("([^"]+)"\)\s*', cond.get("expression", ""))

    if not match:
        return None

    return f"projects/{project_number}/secrets/{secret_name}".startswith(match.group(1))


# --- recoleccion -------------------------------------------------------------------------------------------------

class Collector:
    def __init__(self, run, gcloud="gcloud", bq="bq"):
        self.run, self.gcloud, self.bq = run, gcloud, bq
        self.not_verifiable = []

    def json(self, argv, label):
        """JSON de un comando de lectura. Devuelve (datos|None, estado) con estado 'ok' | 'NO_VERIFICABLE' | 'ERROR'."""

        result = self.run(argv)

        if is_denied(result):
            self.not_verifiable.append(label)
            return None, NOT_VERIFIABLE

        if result.returncode != 0:
            return None, "ERROR"

        try:
            return json.loads(result.stdout or "null"), "ok"
        except ValueError:
            return None, "ERROR"

    def gcloud_json(self, *args, label):
        return self.json([self.gcloud, *args, "--format=json"], label)

    def project_iam(self, project):
        data, status = self.gcloud_json("projects", "get-iam-policy", project, label=f"IAM del proyecto {project}")

        return (data or {}).get("bindings", []) if status == "ok" else None, status

    def service_accounts(self, project):
        data, status = self.gcloud_json("iam", "service-accounts", "list", f"--project={project}", label=f"cuentas de servicio de {project}")

        return [a.get("email") for a in (data or [])] if status == "ok" else None, status

    def user_managed_keys(self, project, email):
        data, status = self.gcloud_json("iam", "service-accounts", "keys", "list", f"--iam-account={email}", "--managed-by=user",
                                        f"--project={project}", label=f"llaves de {email}")

        return len(data or []) if status == "ok" else None, status

    def dataset_access(self, project, dataset):
        result = self.run([self.bq, "show", "--format=prettyjson", f"{project}:{dataset}"])

        if is_denied(result):
            self.not_verifiable.append(f"dataset {project}.{dataset}")
            return None, NOT_VERIFIABLE

        if result.returncode != 0:
            return None, "ERROR"                             # p. ej. el dataset no existe

        try:
            return json.loads(result.stdout).get("access", []), "ok"
        except ValueError:
            return None, "ERROR"

    def organization_projects(self):
        result = self.run([self.bq, "query", "--use_legacy_sql=false", "--format=json",
                           f"SELECT DISTINCT proyecto_bigquery AS p FROM `{PROJECT}.catalog_manager.organizaciones`"])

        if result.returncode != 0:
            return None

        try:
            return sorted(row["p"] for row in json.loads(result.stdout))
        except (ValueError, KeyError, TypeError):
            return None


# --- revision ----------------------------------------------------------------------------------------------------

def dataset_member(entry):
    for key in ("userByEmail", "groupByEmail", "iamMember", "domain", "specialGroup", "view", "routine"):
        if key in entry:
            value = entry[key]
            if key == "userByEmail":
                return mask_principal(f"serviceAccount:{value}" if value.endswith(".gserviceaccount.com") else f"user:{value}")
            if key == "groupByEmail":
                return mask_principal(f"group:{value}")
            if key == "iamMember":
                return mask_principal(value)
            return f"{key}:{value if isinstance(value, str) else 'objeto'}"

    return "desconocido"


def review(collector, today=None, project_number="573195873234"):
    """Devuelve la instantanea sanitizada: entradas comparables, cuentas de servicio, hallazgos y alcance no verificable."""

    entries, findings, service_accounts = set(), [], {}
    stats = {"human_principals": 0}

    def finding(severity, resource, text, owner="Owner/Seguridad", status="OPEN"):
        findings.append({"severity": severity, "resource": resource, "finding": text, "owner": owner, "status": status})

    # 1) IAM de cada proyecto permitido
    for project in ALLOWED_PROJECTS:
        bindings, status = collector.project_iam(project)

        if bindings is None:
            finding("INFO", f"proyecto {project}", f"IAM del proyecto {status}: no se puede afirmar nada.", owner="Operador tecnico", status="BLOCKED")
            continue

        for binding in bindings:
            role, cond = binding.get("role", ""), condition_text(binding)

            for member in binding.get("members", []):
                principal = mask_principal(member)
                entries.add(f"iam|{project}|{principal}|{role}|{condition_id(cond)}")

                if is_human(member):
                    stats["human_principals"] += 1

                public = member in PUBLIC_PRINCIPALS

                if public:
                    finding("HIGH", f"proyecto {project}", f"{principal} tiene {role} en el IAM del proyecto.")
                if member.startswith("deleted:"):
                    finding("LOW", f"proyecto {project}", f"Principal eliminado con rol {role}: {principal}")
                if role in BROAD_ROLES and not cond:
                    kind = "persona" if is_human(member) else "cuenta de servicio"
                    finding(BROAD_ROLES[role], f"proyecto {project}", f"{principal} ({kind}) tiene {role} sin condicion.")
                elif role in BROAD_ROLES:
                    finding("LOW", f"proyecto {project}", f"{principal} tiene {role} condicionado ({condition_id(cond)}): revisar la condicion.")
                if member.startswith(("user:", "group:")) and "@" in member and not member.split("@")[1].endswith("grupogranauto.mx"):
                    finding("MEDIUM", f"proyecto {project}", f"Principal de dominio externo: {principal} ({role}).")

                if member == f"serviceAccount:{RUNTIME_SA}":
                    if role not in RUNTIME_ALLOWED_PROJECT_ROLES:
                        finding("HIGH", f"proyecto {project}", f"La cuenta de runtime tiene un rol fuera de su perfil: {role}.")
                    if role == "roles/secretmanager.secretAccessor" and not cond:
                        finding("HIGH", f"proyecto {project}", "secretAccessor SIN condicion para la cuenta de runtime (podria leer todos los secretos).")
                    if role == "roles/firebaseauth.viewer":
                        finding("INFO", f"proyecto {project}", "La cuenta de runtime tiene firebaseauth.viewer (necesario para activar A-31).", status="ACCEPTED")

    # 2) cuentas de servicio y llaves administradas por el usuario
    for project in ALLOWED_PROJECTS:
        emails, status = collector.service_accounts(project)

        if emails is None:
            finding("INFO", f"cuentas de servicio de {project}", f"Listado {status}.", owner="Operador tecnico", status="BLOCKED")
            continue

        for email in emails:
            count, key_status = collector.user_managed_keys(project, email)
            service_accounts.setdefault(project, {})[email] = count if count is not None else key_status
            entries.add(f"sakey|{email}|USER_MANAGED={count if count is not None else key_status}")

            if count:
                finding("CRITICAL" if email == RUNTIME_SA else "HIGH", f"cuenta de servicio {email}", f"Tiene {count} llave(s) USER_MANAGED.")

    # 3) acceso a datasets
    for project, dataset in DATASETS:
        access, status = collector.dataset_access(project, dataset)
        name = f"{project}.{dataset}"

        if access is None:
            if status == NOT_VERIFIABLE:
                finding("INFO", f"dataset {name}", "Acceso NO_VERIFICABLE con bdccenter.", owner="Operador tecnico", status="BLOCKED")
            continue

        for item in access:
            role = item.get("role", item.get("view") and "VIEW" or "-")
            principal = dataset_member(item)
            entries.add(f"dataset|{name}|{principal}|{role}")

            if principal == f"serviceAccount:{RUNTIME_SA}":
                if dataset == "catalog_manager_backups":
                    finding("HIGH", f"dataset {name}", f"La cuenta de runtime tiene acceso ({role}) al dataset de respaldos (A-20).")
                if dataset == "catalog_manager" and role in ("WRITER", "OWNER"):
                    finding("MEDIUM", f"dataset {name}", f"La cuenta de runtime es {role} de catalog_manager: puede modificar o borrar la auditoria mutable (A-32).",
                            status="OPEN")
                if dataset.endswith("_dev") and project == PROJECT:
                    finding("LOW", f"dataset {name}", "La cuenta de runtime de produccion tiene acceso a un dataset DEV (A-21).")
                if role == "OWNER":
                    finding("HIGH", f"dataset {name}", "La cuenta de runtime es OWNER del dataset.")
            if principal in PUBLIC_PRINCIPALS or principal.startswith("specialGroup:allAuthenticatedUsers"):
                finding("HIGH", f"dataset {name}", f"Acceso publico: {principal} ({role}).")

    # 4) Secret Manager: acceso EFECTIVO de la cuenta de runtime (rol + recurso + condicion)
    secrets, status = collector.gcloud_json("secrets", "list", f"--project={PROJECT}", label="lista de secretos")
    runtime_secret_access = {}

    if secrets is None:
        finding("INFO", "Secret Manager", f"Listado de secretos {status}.", owner="Operador tecnico", status="BLOCKED")
    else:
        project_bindings, _ = collector.project_iam(PROJECT)

        for secret in secrets:
            name = secret["name"].rsplit("/", 1)[-1]
            decisions = [evaluate_secret_condition(condition_text(b), name, project_number)
                         for b in (project_bindings or [])
                         if b.get("role") in ("roles/secretmanager.secretAccessor", "roles/secretmanager.admin")
                         and f"serviceAccount:{RUNTIME_SA}" in b.get("members", [])]
            policy, pstatus = collector.gcloud_json("secrets", "get-iam-policy", name, f"--project={PROJECT}", label=f"IAM del secreto {name}")
            direct = any(f"serviceAccount:{RUNTIME_SA}" in b.get("members", []) and b.get("role") in ("roles/secretmanager.secretAccessor", "roles/secretmanager.admin")
                         for b in (policy or {}).get("bindings", []))
            effective = "si" if (True in decisions or direct) else ("indeterminado" if None in decisions else "no")
            runtime_secret_access[name] = effective
            entries.add(f"secret-access|{RUNTIME_SA}|{name}|{effective}")

            if effective != "no" and not name.startswith("ftp-"):
                finding("HIGH", f"secreto {name}", "La cuenta de runtime puede leer un secreto que no es del FTP (A-04).")

    # 5) Cloud Run: servicios y acceso publico
    services, status = collector.gcloud_json("run", "services", "list", f"--project={PROJECT}", label="servicios de Cloud Run")
    run_summary = {"total": None, "public": [], "catalog_manager_deployed": None}

    if services is None:
        finding("INFO", "Cloud Run", f"Listado {status}.", owner="Operador tecnico", status="BLOCKED")
    else:
        names = [s["metadata"]["name"] for s in services]
        run_summary["total"] = len(names)
        run_summary["catalog_manager_deployed"] = any(n.startswith("catalog-manager") for n in names)

        for service in services:
            name, region = service["metadata"]["name"], service["metadata"].get("labels", {}).get("cloud.googleapis.com/location", "")
            policy, pstatus = collector.gcloud_json("run", "services", "get-iam-policy", name, f"--project={PROJECT}", f"--region={region}",
                                                    label=f"IAM del servicio {name}")
            if policy is None:
                continue
            for binding in policy.get("bindings", []):
                for member in binding.get("members", []):
                    if member in PUBLIC_PRINCIPALS:
                        run_summary["public"].append(name)
                        entries.add(f"public|run:{name}|{member}|{binding.get('role')}")
                        ours = name.startswith("catalog-manager")
                        finding("HIGH" if ours else "MEDIUM", f"Cloud Run {name}", f"{member} con {binding.get('role')}"
                                + ("" if ours else " (servicio de otro sistema; ver A-12)"), owner="Duenos del servicio" if not ours else "Owner/Seguridad")

        if not run_summary["catalog_manager_deployed"]:
            finding("INFO", "Cloud Run", "Catalog Manager NO esta desplegado (A-26).", owner="Dev", status="BLOCKED")

    # 6) Storage y Logging de Catalog Manager (A-34 / A-32)
    buckets, status = collector.gcloud_json("storage", "buckets", "list", f"--project={PROJECT}", label="buckets de Cloud Storage")
    bucket_names = [b.get("name", "") for b in (buckets or [])]
    storage = {"total": len(bucket_names) if buckets is not None else None,
               "catalog_manager_bucket": any(n.startswith("catalog-manager-") for n in bucket_names) if buckets is not None else None}
    finding("INFO", "Cloud Storage", "IAM de los buckets NO_VERIFICABLE con bdccenter (sin storage.buckets.getIamPolicy): exposicion publica por IAM no confirmada.",
            owner="Operador tecnico", status="BLOCKED")

    log_buckets, _ = collector.gcloud_json("logging", "buckets", "list", f"--project={PROJECT}", label="buckets de Logging")
    sinks, _ = collector.gcloud_json("logging", "sinks", "list", f"--project={PROJECT}", label="sinks de Logging")
    logging_state = {
        "audit_bucket": any("catalog-manager-audit" in b.get("name", "") for b in (log_buckets or [])) if log_buckets is not None else None,
        "audit_sink": any("catalog-manager-audit" in s.get("name", "") for s in (sinks or [])) if sinks is not None else None,
    }

    collector.not_verifiable.append("IAM de los buckets de Cloud Storage")

    # 6b) identidades de despliegue (A-22) y roles personalizados
    pools, wif_status = collector.gcloud_json("iam", "workload-identity-pools", "list", "--location=global", f"--project={PROJECT}", label="Workload Identity pools")
    custom, _ = collector.gcloud_json("iam", "roles", "list", f"--project={PROJECT}", label="roles personalizados")
    identities = {
        "workload_identity_pools": len(pools) if pools is not None else wif_status,
        "custom_roles": len(custom) if custom is not None else NOT_VERIFIABLE,
        "deploy_service_account": any(e.startswith("catalog-manager-deploy") for e in service_accounts.get(PROJECT, {})),
    }
    if identities["workload_identity_pools"] == 0 or not identities["deploy_service_account"]:
        finding("INFO", "CI/CD", "WIF y la cuenta de despliegue de Catalog Manager NO existen (A-22 pendiente).", owner="Dev", status="BLOCKED")

    # 7) organizacion y Workspace
    _, org_status = collector.gcloud_json("organizations", "get-iam-policy", ORGANIZATION, label="IAM de la organizacion")
    org_note = "visible" if org_status == "ok" else NOT_VERIFIABLE
    finding("INFO", "Organizacion", f"IAM de la organizacion {org_note}. Un resumen de proyecto no es una auditoria org-wide; Workspace/2SV fuera de alcance.",
            owner="Owner de la organizacion", status="BLOCKED" if org_status != "ok" else "OPEN")

    # 8) proyectos nuevos en la tabla real de organizaciones
    registered = collector.organization_projects()

    if registered is None:
        finding("INFO", "organizaciones", "No se pudo leer catalog_manager.organizaciones para comparar la lista de proyectos.", owner="Operador tecnico", status="BLOCKED")
    else:
        for project in registered:
            if project not in ALLOWED_PROJECTS:
                finding("HIGH", f"proyecto {project}", "Aparece en catalog_manager.organizaciones pero NO esta en la lista cerrada del script: revisarlo y agregarlo.")

    findings.sort(key=lambda f: (SEVERITIES.index(f["severity"]), f["resource"], f["finding"]))

    return {
        "schema": SCHEMA_VERSION,
        "date": (today or datetime.date.today()).isoformat(),
        "account": ACCOUNT,
        "projects": list(ALLOWED_PROJECTS),
        "not_verifiable": sorted(set(collector.not_verifiable) | {"IAM de la organizacion" if org_status != "ok" else ""} - {""}),
        "runtime_secret_access": runtime_secret_access,
        "cloud_run": run_summary,
        "storage": storage,
        "logging": logging_state,
        "identities": identities,
        "service_accounts": service_accounts,
        "human_principals_seen": stats["human_principals"],
        "entries": sorted(entries),
        "findings": findings,
    }


# --- comparacion -------------------------------------------------------------------------------------------------

def compare(previous, current):
    """Cambios entre dos revisiones: principales/roles nuevos o retirados, llaves, publicos y condiciones cambiadas."""

    old, new = set(previous.get("entries", [])), set(current.get("entries", []))
    changes = {"added": sorted(new - old), "removed": sorted(old - new), "condition_changed": [], "new_user_managed_keys": [], "new_public": []}

    def key(entry):
        parts = entry.split("|")

        return "|".join(parts[:4]) if parts[0] == "iam" else None

    old_keys = {key(e): e for e in old - new if key(e)}
    new_keys = {key(e): e for e in new - old if key(e)}

    for shared in sorted(set(old_keys) & set(new_keys)):
        changes["condition_changed"].append(shared)

    changes["added"] = [e for e in changes["added"] if key(e) not in set(old_keys)]
    changes["removed"] = [e for e in changes["removed"] if key(e) not in set(new_keys)]
    changes["new_user_managed_keys"] = [e for e in changes["added"] if e.startswith("sakey|") and not e.endswith("USER_MANAGED=0")]
    changes["new_public"] = [e for e in changes["added"] if e.startswith("public|")]

    return changes


def render(snapshot, changes=None, out=print):
    out(f"Revision IAM {snapshot['date']} | cuenta: {snapshot['account']} | proyectos: {len(snapshot['projects'])}")
    out(f"NO verificable: {', '.join(snapshot['not_verifiable']) or 'nada'}")

    for severity in SEVERITIES:
        items = [f for f in snapshot["findings"] if f["severity"] == severity]
        if items:
            out(f"\n[{severity}] {len(items)}")
            for item in items:
                out(f"  - ({item['status']}) {item['resource']}: {item['finding']}")

    if changes is not None:
        out("\nCambios desde la revision anterior:")
        for name in ("added", "removed", "condition_changed", "new_user_managed_keys", "new_public"):
            out(f"  {name}: {len(changes[name])}")
            for item in changes[name][:50]:
                out(f"    {item}")


def check_identity(run=subprocess.run, which=shutil.which):
    gcloud = which("gcloud") or which("gcloud.cmd")

    if not gcloud:
        raise Abort("gcloud no esta instalado. No se hace nada.")

    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        raise Abort(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        raise Abort(f"{ACCOUNT} no tiene una sesion valida (ejecutar `gcloud auth login`). No se hace nada.")

    return gcloud


def main(argv=None, runner=subprocess_runner, identity=check_identity, out=print):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", default=PROJECT, help="solo base-maestra-gn (proyecto principal)")
    parser.add_argument("--out", help="archivo del resumen sanitizado (JSON)")
    parser.add_argument("--compare", help="resumen de la revision anterior")
    args = parser.parse_args(argv)

    try:
        if args.project != PROJECT:
            raise Abort(f"--project solo admite {PROJECT}; los demas proyectos de datos vienen de la lista cerrada del script.")

        gcloud = identity()
        bq = shutil.which("bq") or shutil.which("bq.cmd") or "bq"
        snapshot = review(Collector(runner, gcloud=gcloud, bq=bq))
        changes = None

        if args.compare:
            with open(args.compare, encoding="utf-8") as handle:
                changes = compare(json.load(handle), snapshot)

        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                json.dump(snapshot, handle, ensure_ascii=False, indent=1, sort_keys=True)
                handle.write("\n")

        render(snapshot, changes, out)
    except Abort as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
