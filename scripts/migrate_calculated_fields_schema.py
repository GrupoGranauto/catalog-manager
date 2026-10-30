"""Campos calculados: agrega `catalogos_campos.calculo` (JSON NULLABLE), donde se guarda la formula normalizada de un campo calculado (NULL = campo normal).

Seguro e idempotente: solo `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`; no borra, no recrea ni toca filas. Si la columna ya existe con otro tipo se detiene.
Usa UNICAMENTE bdccenter@grupogranauto.mx. A diferencia de los demas scripts de migracion (solo PRODUCCION), este requiere `--environment` siempre y por ahora
SOLO ofrece `development` (base-maestra-gn.catalog_manager_dev): la migracion de produccion se habilitara en la fase de despliegue, con autorizacion expresa.

El servicio no necesita esta columna mientras CALCULATED_FIELDS_ENABLED este apagada (valor por defecto): con la bandera apagada nunca la lee ni la escribe.

    python scripts/migrate_calculated_fields_schema.py --environment development                # dry-run
    python scripts/migrate_calculated_fields_schema.py --apply --environment development
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
COLUMN, COLUMN_TYPE = "calculo", "JSON"

# Entornos que este script puede migrar -> tabla `catalogos_campos` de ese entorno.
TARGETS = {"development": f"{PROJECT}.catalog_manager_dev.catalogos_campos"}


def resolve_target(environment) -> str:
    """Tabla a migrar para el entorno pedido; cualquier otro caso (sin entorno, produccion, desconocido) se niega sin tocar nada."""

    if environment is None:
        sys.exit("Indica el entorno con --environment development. No se hace nada.")

    if environment == "production":
        sys.exit("La migracion de produccion aun no esta habilitada para este script (se hara en la fase de despliegue). No se hace nada.")

    if environment not in TARGETS:
        sys.exit(f"Entorno '{environment}' no valido: solo development. No se hace nada.")

    return TARGETS[environment]


def token(run=subprocess.run, which=shutil.which) -> str:
    gcloud = which("gcloud") or which("gcloud.cmd")
    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def plan(table: str, existing: dict) -> list[str]:
    if COLUMN in existing:
        if existing[COLUMN] != COLUMN_TYPE:
            sys.exit(f"{COLUMN} ya existe con el tipo {existing[COLUMN]}. Se detiene.")

        return []

    return [f"ALTER TABLE `{table}` ADD COLUMN IF NOT EXISTS {COLUMN} {COLUMN_TYPE}"]


def main() -> None:
    apply = "--apply" in sys.argv
    environment = environment_from_argv(sys.argv)
    table = resolve_target(environment)

    print(f"Entorno: {environment} -> {table}")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    statements = plan(table, {f.name: f.field_type for f in client.get_table(table).schema})

    if not statements:
        print("Nada que hacer: la columna ya existe.")
        return

    for statement in statements:
        print(f"  {statement}")

    if not apply:
        print("Dry-run: no se ejecuto nada. Usa --apply --environment development.")
        return

    for statement in statements:
        client.query(statement).result()

    print("Hecho.")


if __name__ == "__main__":
    main()
