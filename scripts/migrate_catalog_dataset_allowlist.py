"""Dataset configurable por catalogo, Paso F-A: crea la allowlist `organization_catalog_datasets` y hace el backfill de la configuracion actual de cada organizacion.

Tabla (clave logica compuesta organizacion/proyecto/dataset; BigQuery no tiene PK ni constraints, los invariantes los hacen cumplir este script, el servicio futuro y las pruebas):
    organizacion_id STRING, proyecto_bigquery STRING, dataset_bigquery STRING, es_default BOOL, activo BOOL, created_at TIMESTAMP, updated_at TIMESTAMP
Invariantes: varias filas activas por organizacion; como maximo UN default y activo; proyecto = proyecto de la organizacion; sin vacios ni duplicados.

Backfill: por cada organizacion se inserta (proyecto_bigquery, dataset_catalogos) como opcion activa y default. NO toca `catalogos.proyecto_bigquery/dataset_bigquery` ni `organizaciones`.
Las anomalias (vacio, formato invalido, dataset tecnico/prohibido, fuera de la barrera del entorno) se REPORTAN y esa organizacion NO se migra: nunca se corrigen en silencio.

Seguro e idempotente: `CREATE TABLE IF NOT EXISTS` + INSERT con `WHERE NOT EXISTS` de las filas que faltan; una segunda ejecucion no hace nada.
Usa UNICAMENTE bdccenter@grupogranauto.mx. Requiere `--environment` SIEMPRE y es dry-run por defecto. Produccion exige ademas `--allow-production` (y autorizacion de promocion). NO imprime secretos.

ORDEN DE MIGRACIONES antes de desplegar el codigo dependiente:
    1. scripts/migrate_field_structure_control.py
    2. scripts/migrate_catalog_type.py
    3. scripts/migrate_catalog_dataset_allowlist.py          (este)
    4. deploy

    python scripts/migrate_catalog_dataset_allowlist.py --environment development                           # dry-run DEV
    python scripts/migrate_catalog_dataset_allowlist.py --apply --environment development
    python scripts/migrate_catalog_dataset_allowlist.py --environment production --allow-production          # dry-run PROD
"""

import shutil
import subprocess
import sys
from pathlib import Path

from _environment import environment_from_argv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.environments import Environment, catalog_barrier  # noqa: E402
from app.services.catalog_dataset_policy import AllowlistEntry, allowlist_problems, plan_backfill  # noqa: E402

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
TABLE = "organization_catalog_datasets"
ORGANIZATIONS = "organizaciones"
SCHEMA = (
    "organizacion_id STRING NOT NULL, proyecto_bigquery STRING NOT NULL, dataset_bigquery STRING NOT NULL, "
    "es_default BOOL NOT NULL, activo BOOL NOT NULL, created_at TIMESTAMP NOT NULL, updated_at TIMESTAMP NOT NULL"
)

# Dataset de metadatos por entorno. Produccion es una constante fija, nunca derivada de argumentos ni de variables de entorno.
DATASETS = {"development": "catalog_manager_dev"}
PRODUCTION_DATASET = "catalog_manager"


def resolve_dataset(environment, allow_production: bool = False) -> str:
    if environment is None:
        sys.exit("Indica el entorno con --environment development|production. No se hace nada.")

    if environment == "production":
        if not allow_production:
            sys.exit("Produccion exige --allow-production explicito (ni siquiera el dry-run se hace sin el). No se hace nada.")

        return PRODUCTION_DATASET

    if environment not in DATASETS:
        sys.exit(f"Entorno '{environment}' no valido: development o production. No se hace nada.")

    return DATASETS[environment]


def token(run=subprocess.run, which=shutil.which) -> str:
    gcloud = which("gcloud") or which("gcloud.cmd")
    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def barrier_for(environment: str):
    return catalog_barrier(Environment.PRODUCTION if environment == "production" else Environment.DEVELOPMENT)


def create_statement(dataset: str) -> str:
    return f"CREATE TABLE IF NOT EXISTS `{PROJECT}.{dataset}.{TABLE}` ({SCHEMA})"


def insert_statement(dataset: str) -> str:
    """INSERT parametrizado de UNA fila, solo si no existe (idempotente incluso ante una carrera)."""

    table = f"`{PROJECT}.{dataset}.{TABLE}`"

    return (
        f"INSERT INTO {table} (organizacion_id, proyecto_bigquery, dataset_bigquery, es_default, activo, created_at, updated_at) "
        f"SELECT @organizacion_id, @proyecto_bigquery, @dataset_bigquery, @es_default, TRUE, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP() "
        f"FROM (SELECT 1) WHERE NOT EXISTS (SELECT 1 FROM {table} x WHERE x.organizacion_id = @organizacion_id "
        f"AND x.proyecto_bigquery = @proyecto_bigquery AND x.dataset_bigquery = @dataset_bigquery)"
    )


def make_plan(organizations: list[dict], existing: list[AllowlistEntry], environment: str):
    return plan_backfill(organizations, existing, barrier_for(environment))


def verify(organizations: list[dict], entries: list[AllowlistEntry], environment: str) -> list[str]:
    """Problemas de integridad de la allowlist resultante (solo de organizaciones SIN anomalia: las anomalias se reportan aparte)."""

    projects = {str(o["organizacion_id"]): o["proyecto_bigquery"] for o in organizations}

    return [f"{p.code}: {p.detail} {p.key}" for p in allowlist_problems(projects, entries, barrier_for(environment))]


def inspect_state(client, dataset: str) -> tuple[bool, list[dict], list[AllowlistEntry]]:
    """(la tabla existe, organizaciones, filas existentes de la allowlist). Solo lecturas."""

    from google.api_core.exceptions import NotFound

    base = f"{PROJECT}.{dataset}"
    organizations = [
        dict(row)
        for row in client.query(f"SELECT organizacion_id, proyecto_bigquery, dataset_catalogos FROM `{base}.{ORGANIZATIONS}` ORDER BY organizacion_id").result()
    ]

    try:
        client.get_table(f"{base}.{TABLE}")
    except NotFound:
        return False, organizations, []

    rows = client.query(
        f"SELECT organizacion_id, proyecto_bigquery, dataset_bigquery, es_default, activo FROM `{base}.{TABLE}` ORDER BY organizacion_id, proyecto_bigquery, dataset_bigquery"
    ).result()
    existing = [AllowlistEntry(r["organizacion_id"], r["proyecto_bigquery"], r["dataset_bigquery"], bool(r["es_default"]), bool(r["activo"])) for r in rows]

    return True, organizations, existing


def apply_plan(client, dataset: str, table_exists: bool, inserts: list[AllowlistEntry]) -> None:
    from google.cloud import bigquery

    if not table_exists:
        client.query(create_statement(dataset)).result()

    for entry in inserts:
        config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("organizacion_id", "STRING", entry.organizacion_id),
                bigquery.ScalarQueryParameter("proyecto_bigquery", "STRING", entry.proyecto_bigquery),
                bigquery.ScalarQueryParameter("dataset_bigquery", "STRING", entry.dataset_bigquery),
                bigquery.ScalarQueryParameter("es_default", "BOOL", entry.es_default),
            ]
        )
        client.query(insert_statement(dataset), job_config=config).result()


def report(environment: str, dataset: str, table_exists: bool, organizations: list[dict], existing: list[AllowlistEntry], plan, apply: bool) -> None:
    print(f"Entorno: {environment} -> project={PROJECT} metadata={dataset} table={TABLE} ({'existe' if table_exists else 'NO existe: se creara'})")
    print(f"Organizaciones inspeccionadas: {len(organizations)}")
    print(f"Filas existentes en la allowlist: {len(existing)}")
    print(f"Filas a insertar: {len(plan.inserts)}")

    for entry in plan.inserts:
        print(f"  + {entry.organizacion_id}: {entry.proyecto_bigquery}.{entry.dataset_bigquery} (default={entry.es_default})")

    print(f"Organizaciones ya migradas: {len(plan.already)}")
    print(f"Anomalias / datasets rechazados: {len(plan.anomalies)}")

    for problem in plan.anomalies:
        print(f"  ! {problem.code}: {problem.detail} {problem.key}")

    if not apply:
        print("NO ejecutado (dry-run): " + ("CREATE TABLE y " if not table_exists else "") + f"{len(plan.inserts)} INSERT(s). Ninguna escritura realizada.")
    print("NUNCA se modifica: catalogos.proyecto_bigquery/dataset_bigquery, organizaciones, IAM, ninguna tabla de catalogo.")


def main() -> None:
    apply = "--apply" in sys.argv
    environment = environment_from_argv(sys.argv)
    dataset = resolve_dataset(environment, "--allow-production" in sys.argv)

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    table_exists, organizations, existing = inspect_state(client, dataset)
    plan = make_plan(organizations, existing, environment)

    report(environment, dataset, table_exists, organizations, existing, plan, apply)

    anomalous = {problem.key[0] for problem in plan.anomalies if problem.key}
    healthy = [o for o in organizations if str(o["organizacion_id"]) not in anomalous]
    preview = verify(healthy, existing + plan.inserts, environment)

    if preview:
        print("AVISO: la allowlist resultante no cumple los invariantes (no se corrige):")
        for line in preview:
            print(f"  ! {line}")

        if apply:
            sys.exit("Se aborta sin escribir: corrige primero las inconsistencias.")

    if not apply:
        print(f"Dry-run: no se ejecuto nada. Usa --apply --environment {environment}" + (" --allow-production." if environment == "production" else "."))
        return

    if not plan.inserts and table_exists:
        print("Nada que hacer: la allowlist ya esta al dia.")
        return

    apply_plan(client, dataset, table_exists, plan.inserts)

    _, _, after = inspect_state(client, dataset)
    problems = verify(healthy, after, environment)

    if problems:
        sys.exit("Verificacion fallida: " + "; ".join(problems))

    print(f"Hecho. Verificado: {len(after)} fila(s), un default activo por organizacion, sin duplicados.")


if __name__ == "__main__":
    main()
