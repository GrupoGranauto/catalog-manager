"""Soporte para catalogos normales y de objetivos, Paso A: agrega `catalogos.tipo_catalogo` (STRING NULLABLE) y marca todos los catalogos existentes como `normal`.

Valores validos: `normal` y `objetivos`. El tipo es inmutable despues de crear el catalogo (v1): este script solo rellena los NULL con `normal`; NUNCA cambia un valor que ya exista.

Seguro e idempotente: `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` y un `UPDATE ... SET tipo_catalogo = 'normal' WHERE tipo_catalogo IS NULL` (no toca ninguna otra columna, ni `fecha_actualizacion`).
Una segunda ejecucion no hace nada. Despues de aplicar verifica que no queden NULL y avisa (sin modificar) si hay valores que no sean `normal`/`objetivos`.
Usa UNICAMENTE bdccenter@grupogranauto.mx. Requiere `--environment` SIEMPRE y es dry-run por defecto. Produccion exige ademas `--allow-production` (y autorizacion de promocion).

ORDEN DE MIGRACIONES antes de desplegar el codigo que depende de ellas:
    1. scripts/migrate_field_structure_control.py
    2. scripts/migrate_catalog_type.py          (este)
    3. deploy del codigo dependiente
El codigo nuevo lee `COALESCE(tipo_catalogo, 'normal')` y escribe la columna al crear catalogos: sin la columna esas consultas fallan, por eso la migracion va ANTES del despliegue.

    python scripts/migrate_catalog_type.py --environment development                           # dry-run DEV
    python scripts/migrate_catalog_type.py --apply --environment development
    python scripts/migrate_catalog_type.py --environment production --allow-production          # dry-run PROD
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
TABLE = "catalogos"
COLUMN, COLUMN_TYPE = "tipo_catalogo", "STRING"
DEFAULT_TYPE = "normal"
VALID_TYPES = ("normal", "objetivos")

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


def plan(dataset: str, column_exists: bool, nulls: int) -> list[str]:
    """Sentencias necesarias. Sin columna: agregarla y rellenar. Con columna: solo rellenar si quedan NULL. Con todo al dia: nada."""

    table = f"`{PROJECT}.{dataset}.{TABLE}`"
    statements = []

    if not column_exists:
        statements.append(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {COLUMN} {COLUMN_TYPE}")

    if not column_exists or nulls > 0:
        statements.append(f"UPDATE {table} SET {COLUMN} = '{DEFAULT_TYPE}' WHERE {COLUMN} IS NULL")

    return statements


def verify(nulls: int, invalid: list[str]) -> list[str]:
    """Problemas tras aplicar: NULL que quedaron o valores fuera de `normal`/`objetivos` (se informan, nunca se corrigen)."""

    problems = []

    if nulls > 0:
        problems.append(f"quedan {nulls} catalogo(s) con {COLUMN} NULL")

    if invalid:
        problems.append(f"valores no validos en {COLUMN}: {', '.join(sorted(set(invalid)))}")

    return problems


def inspect_state(client, dataset: str) -> tuple[bool, int, list[str]]:
    """(la columna existe, catalogos con NULL, valores no validos). Solo lecturas."""

    base = f"{PROJECT}.{dataset}"
    exists = any(column.name == COLUMN for column in client.get_table(f"{base}.{TABLE}").schema)

    if not exists:
        return False, 0, []

    nulls = list(client.query(f"SELECT COUNT(*) AS n FROM `{base}.{TABLE}` WHERE {COLUMN} IS NULL").result())[0]["n"]
    valid = ", ".join(f"'{value}'" for value in VALID_TYPES)
    invalid = [row["v"] for row in client.query(f"SELECT DISTINCT {COLUMN} AS v FROM `{base}.{TABLE}` WHERE {COLUMN} IS NOT NULL AND {COLUMN} NOT IN ({valid})").result()]

    return True, nulls, invalid


def main() -> None:
    apply = "--apply" in sys.argv
    environment = environment_from_argv(sys.argv)
    dataset = resolve_dataset(environment, "--allow-production" in sys.argv)

    print(f"Entorno: {environment} -> project={PROJECT} dataset={dataset} table={TABLE} column={COLUMN} type={COLUMN_TYPE}")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    column_exists, nulls, invalid = inspect_state(client, dataset)

    print(f"current: columna {'PRESENT' if column_exists else 'ABSENT'}; catalogos con {COLUMN} NULL: {nulls if column_exists else 'todos (columna nueva)'}")

    if invalid:
        print(f"AVISO: valores no validos ya presentes (no se modifican): {', '.join(sorted(set(invalid)))}")

    statements = plan(dataset, column_exists, nulls)

    if not statements:
        print(f"Nada que hacer: {COLUMN} existe y ningun catalogo esta en NULL.")
        return

    for statement in statements:
        print(f"  {statement}")

    if not apply:
        print(f"Dry-run: no se ejecuto nada. Usa --apply --environment {environment}" + (" --allow-production." if environment == "production" else "."))
        return

    for statement in statements:
        client.query(statement).result()

    _, nulls_after, invalid_after = inspect_state(client, dataset)
    problems = verify(nulls_after, invalid_after)

    if problems:
        sys.exit("Verificacion fallida: " + "; ".join(problems))

    print(f"Hecho. Verificado: ningun catalogo con {COLUMN} NULL.")


if __name__ == "__main__":
    main()
