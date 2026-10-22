"""A-28: agrega `catalog_manager.catalogos.borrado_estado` (STRING NULLABLE), el estado de la eliminacion definitiva.

Seguro e idempotente: solo `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`; no borra, no recrea ni toca filas (NULL = solicitud
sin iniciar). Usa UNICAMENTE bdccenter@grupogranauto.mx. Opera sobre PRODUCCION: escribir exige `--environment production`
(A-21). Debe aplicarse ANTES del primer despliegue: sin la columna, aprobar una eliminacion falla de forma segura (500
generico, antes de borrar nada).

    python scripts/migrate_catalog_delete_state.py                                 # dry-run
    python scripts/migrate_catalog_delete_state.py --apply --environment production
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv, require_environment

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
TABLE = f"{PROJECT}.catalog_manager.catalogos"
COLUMN, COLUMN_TYPE = "borrado_estado", "STRING"


def token(run=subprocess.run, which=shutil.which) -> str:
    gcloud = which("gcloud") or which("gcloud.cmd")
    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def plan(existing: dict) -> list[str]:
    if COLUMN in existing:
        if existing[COLUMN] != COLUMN_TYPE:
            sys.exit(f"{COLUMN} ya existe con el tipo {existing[COLUMN]}. Se detiene.")

        return []

    return [f"ALTER TABLE `{TABLE}` ADD COLUMN IF NOT EXISTS {COLUMN} {COLUMN_TYPE}"]


def main() -> None:
    apply = "--apply" in sys.argv
    require_environment(environment_from_argv(sys.argv), apply, "migrate_catalog_delete_state.py")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    statements = plan({f.name: f.field_type for f in client.get_table(TABLE).schema})

    if not statements:
        print("Nada que hacer: la columna ya existe.")
        return

    for statement in statements:
        print(f"  {statement}")

    if not apply:
        print("Dry-run: no se ejecuto nada. Usa --apply --environment production.")
        return

    for statement in statements:
        client.query(statement).result()

    print("Hecho.")


if __name__ == "__main__":
    main()
