"""E3.2: agrega a `operaciones_registro_imagen` las columnas del guardado diferido (`datos` y `vence_en`).

ADITIVA e idempotente: `ADD COLUMN IF NOT EXISTS`, sin tocar filas ni otras tablas. Requiere que ya exista la tabla de scripts/migrate_image_operations_table.py. Usa UNICAMENTE bdccenter@grupogranauto.mx.
Aplicar ANTES de encender IMAGE_OPERATIONS_DEFERRED. Reversion: IMAGE_OPERATIONS_DEFERRED=off; las columnas pueden quedarse (nadie las lee con la bandera apagada).

    python scripts/migrate_image_operations_deferred.py                                                 # dry-run
    python scripts/migrate_image_operations_deferred.py --apply --environment development
"""

import sys

from _environment import control_dataset, environment_from_argv
from migrate_image_cleanup_table import PROJECT, token  # noqa: F401
from migrate_image_operations_table import NAME


def statements(dataset: str) -> list[str]:
    table = f"`{PROJECT}.{dataset}.{NAME}`"

    return [
        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS datos STRING OPTIONS (description = 'E3.2: datos del registro recibido (JSON); NULL al confirmar, cancelar o vencer')",
        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS vence_en TIMESTAMP OPTIONS (description = 'E3.2: vigencia de la recepcion (24 h, reloj de BigQuery)')",
    ]


def main() -> None:
    apply = "--apply" in sys.argv
    dataset = control_dataset(environment_from_argv(sys.argv), apply, "migrate_image_operations_deferred.py")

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
