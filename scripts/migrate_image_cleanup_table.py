"""A-28: crea `catalog_manager.imagenes_pendientes`, el estado DURABLE de la limpieza de imagenes de registros eliminados.

Seguro e idempotente: solo `CREATE TABLE IF NOT EXISTS` (no borra, no recrea, no modifica nada existente). Usa UNICAMENTE
bdccenter@grupogranauto.mx. Opera sobre PRODUCCION: escribir exige `--environment production` (A-21). Debe aplicarse ANTES
del primer despliegue (junto con migrate_catalog_delete_state.py): sin la tabla, eliminar un registro CON imagen falla de
forma segura (500 generico) antes de borrar nada; los registros sin imagen no se ven afectados.

    python scripts/migrate_image_cleanup_table.py                                  # dry-run
    python scripts/migrate_image_cleanup_table.py --apply --environment production
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv, require_environment

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
TABLE = f"{PROJECT}.catalog_manager.imagenes_pendientes"

DDL = f"""CREATE TABLE IF NOT EXISTS `{TABLE}` (
  cleanup_id STRING NOT NULL,
  registro_id STRING NOT NULL,
  organizacion_id STRING NOT NULL,
  catalogo_id STRING NOT NULL,
  campo STRING,
  archivo STRING NOT NULL,
  carpeta STRING NOT NULL,
  raiz STRING NOT NULL,
  destino STRING NOT NULL,
  estado STRING NOT NULL,
  intentos INT64,
  creado TIMESTAMP,
  actualizado TIMESTAMP
)
OPTIONS (description = "A-28: limpieza durable de imagenes (mover a papelera) de registros eliminados")"""


def token(run=subprocess.run, which=shutil.which) -> str:
    gcloud = which("gcloud") or which("gcloud.cmd")
    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def main() -> None:
    apply = "--apply" in sys.argv
    require_environment(environment_from_argv(sys.argv), apply, "migrate_image_cleanup_table.py")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))

    try:
        client.get_table(TABLE)
        print("Nada que hacer: la tabla ya existe.")
        return
    except Exception as error:
        if error.__class__.__name__ != "NotFound":
            raise

    print(DDL)

    if not apply:
        print("Dry-run: no se ejecuto nada. Usa --apply --environment production.")
        return

    client.query(DDL).result()
    print("Hecho.")


if __name__ == "__main__":
    main()
