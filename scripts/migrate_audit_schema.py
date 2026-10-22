"""A-16: agrega a `catalog_manager.auditoria` las columnas nuevas (todas NULLABLE).

Seguro y idempotente: solo `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`. No borra, no recrea, no cambia
tipos y no toca las filas existentes. Usa UNICAMENTE la cuenta bdccenter@grupogranauto.mx (token de
`gcloud auth print-access-token --account=...`); si falta sesion o permiso, se detiene.

    python scripts/migrate_audit_schema.py            # solo muestra el plan (dry-run)
    python scripts/migrate_audit_schema.py --apply --environment production   # ejecuta el plan (A-21: explicito)
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv, require_environment

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
TABLE = f"{PROJECT}.catalog_manager.auditoria"

# (columna, tipo, para que sirve)
NEW_COLUMNS = [
    ("resultado", "STRING", "SUCCESS / REJECTED / FAILURE"),
    ("codigo_estado", "INT64", "estado HTTP de la operacion"),
    ("request_id", "STRING", "X-Request-ID (correlacion con respuesta y logs)"),
    ("tipo_recurso", "STRING", "recurso que no es un registro (usuario_organizacion...)"),
    ("recurso_id", "STRING", "id del recurso anterior"),
    ("metadata", "STRING", "JSON acotado y sanitizado (conteos, campos cambiados...)"),
]


# BigQuery devuelve INTEGER para INT64 (y FLOAT/BOOLEAN para sus alias).
ALIASES = {"INTEGER": "INT64", "FLOAT": "FLOAT64", "BOOLEAN": "BOOL"}


def token() -> str:
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    active = subprocess.run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = subprocess.run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def main() -> None:
    apply = "--apply" in sys.argv
    require_environment(environment_from_argv(sys.argv), apply, "migrate_audit_schema.py")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    table = client.get_table(TABLE)
    existing = {f.name: f for f in table.schema}

    print(f"Tabla {TABLE}: {table.num_rows} filas, columnas actuales: {', '.join(existing)}")

    plan = []

    for name, field_type, purpose in NEW_COLUMNS:
        if name not in existing:
            plan.append((name, field_type, purpose))
        elif ALIASES.get(existing[name].field_type, existing[name].field_type) != field_type:
            sys.exit(f"La columna {name} ya existe con el tipo {existing[name].field_type} (se esperaba {field_type}). Se detiene.")

    if not plan:
        print("Nada que hacer: todas las columnas existen.")
        return

    print("Plan (solo ADD COLUMN, nullable, sin tocar filas):")

    for name, field_type, purpose in plan:
        print(f"  ALTER TABLE `{TABLE}` ADD COLUMN IF NOT EXISTS {name} {field_type};   -- {purpose}")

    if not apply:
        print("Dry-run: no se ejecuto nada. Usa --apply para ejecutarlo.")
        return

    for name, field_type, _ in plan:
        client.query(f"ALTER TABLE `{TABLE}` ADD COLUMN IF NOT EXISTS {name} {field_type}").result()

    after = client.get_table(TABLE)
    print(f"Hecho. Columnas ahora: {', '.join(f.name for f in after.schema)} | filas: {after.num_rows}")


if __name__ == "__main__":
    main()
