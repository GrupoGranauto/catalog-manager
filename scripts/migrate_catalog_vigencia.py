"""Historico por vigencia (H-B): agrega la metadata de vigencia y marca los catalogos existentes como `actual`.

  * `catalogos.modo_vigencia`        STRING NULLABLE  ('actual' | 'historico'; NULL = actual). Inmutable despues de crear el catalogo.
  * `catalogos_campos.clave_negocio` BOOL   NULLABLE  (campo de la clave de negocio de un catalogo historico; NULL/false = no)
  * `catalogos_campos.versionado`    BOOL   NULLABLE  (campo que genera una nueva vigencia al cambiar; NULL/false = no)

Seguro e idempotente: `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` y `UPDATE catalogos SET modo_vigencia = 'actual' WHERE modo_vigencia IS NULL` (no toca otras columnas ni `fecha_actualizacion`; NUNCA cambia un
valor existente). NO transforma ninguna tabla de catalogo ni escribe `catalogos_campos` (las banderas NULL se leen como false). Una segunda ejecucion no hace nada. Despues de aplicar verifica que no queden
NULL y avisa (sin modificar) si hay valores que no sean `actual`/`historico`.
Usa UNICAMENTE bdccenter@grupogranauto.mx. Requiere `--environment` SIEMPRE y es dry-run por defecto. Produccion exige ademas `--allow-production` (y autorizacion de promocion). NO se ejecuta en produccion.

ORDEN DE MIGRACIONES productivas (la release que incluya el historico, posterior a la pendiente actual):
    1. scripts/migrate_field_structure_control.py
    2. scripts/migrate_catalog_type.py
    3. scripts/migrate_catalog_dataset_allowlist.py
    4. scripts/migrate_catalog_vigencia.py          (este)
    5. scripts/grant_bigquery_access.py en simulacro (grants reales solo si aparecen faltantes)
    6. deploy
El codigo nuevo lee `COALESCE(modo_vigencia, 'actual')` y las banderas de campo con COALESCE, y escribe `modo_vigencia` al crear catalogos: sin las columnas esas consultas fallan, por eso la migracion va ANTES del despliegue.

    python scripts/migrate_catalog_vigencia.py --environment development                           # dry-run DEV
    python scripts/migrate_catalog_vigencia.py --apply --environment development
    python scripts/migrate_catalog_vigencia.py --environment production --allow-production          # dry-run PROD
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
CATALOGS = "catalogos"
FIELDS = "catalogos_campos"
MODE_COLUMN, MODE_TYPE = "modo_vigencia", "STRING"
FIELD_COLUMNS = (("clave_negocio", "BOOL"), ("versionado", "BOOL"))
DEFAULT_MODE = "actual"
VALID_MODES = ("actual", "historico")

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


def plan(dataset: str, mode_exists: bool, nulls: int, missing_field_columns: list[str]) -> list[str]:
    """Sentencias necesarias. Todo al dia: ninguna."""

    base = f"`{PROJECT}.{dataset}"
    statements = []

    if not mode_exists:
        statements.append(f"ALTER TABLE {base}.{CATALOGS}` ADD COLUMN IF NOT EXISTS {MODE_COLUMN} {MODE_TYPE}")

    for name, kind in FIELD_COLUMNS:
        if name in missing_field_columns:
            statements.append(f"ALTER TABLE {base}.{FIELDS}` ADD COLUMN IF NOT EXISTS {name} {kind}")

    if not mode_exists or nulls > 0:
        statements.append(f"UPDATE {base}.{CATALOGS}` SET {MODE_COLUMN} = '{DEFAULT_MODE}' WHERE {MODE_COLUMN} IS NULL")

    return statements


def verify(nulls: int, invalid: list[str], missing_field_columns: list[str]) -> list[str]:
    """Problemas tras aplicar (se informan, nunca se corrigen)."""

    problems = []

    if nulls > 0:
        problems.append(f"quedan {nulls} catalogo(s) con {MODE_COLUMN} NULL")

    if invalid:
        problems.append(f"valores no validos en {MODE_COLUMN}: {', '.join(sorted(set(invalid)))}")

    if missing_field_columns:
        problems.append(f"faltan columnas en {FIELDS}: {', '.join(missing_field_columns)}")

    return problems


def inspect_state(client, dataset: str) -> tuple[bool, int, list[str], list[str]]:
    """(la columna del modo existe, catalogos con NULL, valores no validos, columnas de bandera faltantes en catalogos_campos). Solo lecturas."""

    base = f"{PROJECT}.{dataset}"
    field_columns = {column.name for column in client.get_table(f"{base}.{FIELDS}").schema}
    missing = [name for name, _ in FIELD_COLUMNS if name not in field_columns]
    exists = any(column.name == MODE_COLUMN for column in client.get_table(f"{base}.{CATALOGS}").schema)

    if not exists:
        return False, 0, [], missing

    nulls = list(client.query(f"SELECT COUNT(*) AS n FROM `{base}.{CATALOGS}` WHERE {MODE_COLUMN} IS NULL").result())[0]["n"]
    valid = ", ".join(f"'{value}'" for value in VALID_MODES)
    invalid = [row["v"] for row in client.query(f"SELECT DISTINCT {MODE_COLUMN} AS v FROM `{base}.{CATALOGS}` WHERE {MODE_COLUMN} IS NOT NULL AND {MODE_COLUMN} NOT IN ({valid})").result()]

    return True, nulls, invalid, missing


def main() -> None:
    apply = "--apply" in sys.argv
    environment = environment_from_argv(sys.argv)
    dataset = resolve_dataset(environment, "--allow-production" in sys.argv)

    print(f"Entorno: {environment} -> project={PROJECT} dataset={dataset} | {CATALOGS}.{MODE_COLUMN} {MODE_TYPE}; {FIELDS}.{', '.join(n for n, _ in FIELD_COLUMNS)} BOOL")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    mode_exists, nulls, invalid, missing = inspect_state(client, dataset)

    print(f"current: {MODE_COLUMN} {'PRESENT' if mode_exists else 'ABSENT'}; catalogos con NULL: {nulls if mode_exists else 'todos (columna nueva)'}; banderas faltantes en {FIELDS}: {missing or 'ninguna'}")

    if invalid:
        print(f"AVISO: valores no validos ya presentes (no se modifican): {', '.join(sorted(set(invalid)))}")

    statements = plan(dataset, mode_exists, nulls, missing)

    if not statements:
        print("Nada que hacer: la metadata de vigencia ya esta al dia.")
        return

    for statement in statements:
        print(f"  {statement}")

    if not apply:
        print(f"Dry-run: no se ejecuto nada. Usa --apply --environment {environment}" + (" --allow-production." if environment == "production" else "."))
        return

    for statement in statements:
        client.query(statement).result()

    _, nulls_after, invalid_after, missing_after = inspect_state(client, dataset)
    problems = verify(nulls_after, invalid_after, missing_after)

    if problems:
        sys.exit("Verificacion fallida: " + "; ".join(problems))

    print(f"Hecho. Verificado: ningun catalogo con {MODE_COLUMN} NULL y las banderas de campo existen.")


if __name__ == "__main__":
    main()
