"""Fase 2, Paso D: crea `catalog_field_structure_control` (la tabla de control que serializa TODAS las altas de campos) y hace el backfill de los catalogos existentes.

Cada catalogo necesita EXACTAMENTE una fila de control ANTES de que se le creen campos: sin ella el servicio se niega a insertar (FIELD_STRUCTURE_CONTROL_MISSING). Los catalogos nuevos la reciben
al crearse; este script cubre los que ya existen.

Seguro e idempotente: solo `CREATE TABLE IF NOT EXISTS` y un INSERT de las filas que FALTAN (no toca filas existentes ni catalogos_campos). Usa UNICAMENTE bdccenter@grupogranauto.mx.
Requiere `--environment` siempre y es dry-run por defecto. Produccion exige ademas `--allow-production` (y autorizacion de promocion).

    python scripts/migrate_field_structure_control.py --environment development                           # dry-run DEV
    python scripts/migrate_field_structure_control.py --apply --environment development
    python scripts/migrate_field_structure_control.py --environment production --allow-production          # dry-run PROD
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
CONTROL = "catalog_field_structure_control"

# Dataset por entorno. Produccion es una constante fija, nunca derivada de argumentos ni de variables de entorno.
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


def plan(dataset: str, table_exists: bool, missing: int) -> list[str]:
    """Sentencias necesarias: crear la tabla si falta y, si hay catalogos sin fila (o la tabla es nueva), insertarlas."""

    base = f"{PROJECT}.{dataset}"
    statements = []

    if not table_exists:
        statements.append(
            f"CREATE TABLE IF NOT EXISTS `{base}.{CONTROL}` (catalogo_id STRING NOT NULL, version INT64 NOT NULL, updated_at TIMESTAMP NOT NULL)"
        )

    if missing > 0 or not table_exists:
        statements.append(
            f"INSERT INTO `{base}.{CONTROL}` (catalogo_id, version, updated_at) "
            f"SELECT c.catalogo_id, 0, CURRENT_TIMESTAMP() FROM `{base}.catalogos` c "
            f"WHERE NOT EXISTS (SELECT 1 FROM `{base}.{CONTROL}` x WHERE x.catalogo_id = c.catalogo_id)"
        )

    return statements


def main() -> None:
    apply = "--apply" in sys.argv
    environment = environment_from_argv(sys.argv)
    dataset = resolve_dataset(environment, "--allow-production" in sys.argv)

    print(f"Entorno: {environment} -> project={PROJECT} dataset={dataset} table={CONTROL}")

    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    base = f"{PROJECT}.{dataset}"

    try:
        client.get_table(f"{base}.{CONTROL}")
        table_exists = True
        missing = list(client.query(
            f"SELECT COUNT(*) AS n FROM `{base}.catalogos` c WHERE NOT EXISTS (SELECT 1 FROM `{base}.{CONTROL}` x WHERE x.catalogo_id = c.catalogo_id)"
        ).result())[0]["n"]
    except NotFound:
        table_exists, missing = False, 0

    print(f"current: tabla {'PRESENT' if table_exists else 'ABSENT'}; catalogos sin fila de control: {missing if table_exists else 'todos'}")

    statements = plan(dataset, table_exists, missing)

    if not statements:
        print("Nada que hacer: todos los catalogos tienen su fila de control.")
        return

    for statement in statements:
        print(f"  {statement}")

    if not apply:
        print(f"Dry-run: no se ejecuto nada. Usa --apply --environment {environment}" + (" --allow-production." if environment == "production" else "."))
        return

    for statement in statements:
        client.query(statement).result()

    print("Hecho.")


if __name__ == "__main__":
    main()
