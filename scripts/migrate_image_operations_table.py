"""E3: crea `operaciones_registro_imagen` (registro durable de altas, reemplazos y renombrados con foto) y su fila de bloqueo.

ADITIVA e idempotente: `CREATE TABLE IF NOT EXISTS` y un MERGE que solo inserta la fila de bloqueo si falta. No toca ninguna otra tabla. Usa UNICAMENTE bdccenter@grupogranauto.mx. Aplicar ANTES de
encender IMAGE_OPERATIONS (drain u on): sin la fila de bloqueo no se reserva nada. Reversion: IMAGE_OPERATIONS=off y conservar la tabla; borrarla solo sin operaciones pendientes.

    python scripts/migrate_image_operations_table.py                                                    # dry-run
    python scripts/migrate_image_operations_table.py --apply --environment development
    python scripts/migrate_image_operations_table.py --apply --environment production                   # exige autorizacion propia
"""

import sys

from _environment import control_dataset, environment_from_argv
from migrate_image_cleanup_table import ACCOUNT, PROJECT, token  # noqa: F401 - misma cuenta y mismo proyecto

NAME = "operaciones_registro_imagen"
LOCK_ID = "__lock__"


def statements(dataset: str) -> list[str]:
    table = f"`{PROJECT}.{dataset}.{NAME}`"

    return [
        f"""CREATE TABLE IF NOT EXISTS {table} (
  operacion_id STRING NOT NULL,
  tipo STRING,
  organizacion_id STRING,
  catalogo_id STRING,
  usuario_id STRING,
  registro_id STRING,
  huella STRING,
  estado STRING,
  fence INT64,
  token STRING,
  raiz STRING,
  carpeta STRING,
  campo STRING,
  archivo STRING,
  anterior STRING,
  sha256 STRING,
  bytes INT64,
  error_code STRING,
  intentos INT64,
  lease_hasta TIMESTAMP,
  creado TIMESTAMP,
  actualizado TIMESTAMP
)
OPTIONS (description = "E3: operaciones de registro con foto (reserva, confirmacion y recuperacion)")""",
        f"""MERGE {table} T USING (SELECT '{LOCK_ID}' AS operacion_id) S ON T.operacion_id = S.operacion_id
WHEN NOT MATCHED THEN INSERT (operacion_id, fence, creado, actualizado) VALUES (S.operacion_id, 0, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())""",
    ]


def main() -> None:
    apply = "--apply" in sys.argv
    dataset = control_dataset(environment_from_argv(sys.argv), apply, "migrate_image_operations_table.py")

    for sql in statements(dataset):
        print(sql + ";\n")

    if not apply:
        print("Dry-run: no se ejecuto nada.")
        return

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))

    for sql in statements(dataset):
        client.query(sql, job_config=bigquery.QueryJobConfig(maximum_bytes_billed=50 * 1024 * 1024)).result()

    print("Hecho.")


if __name__ == "__main__":
    main()
