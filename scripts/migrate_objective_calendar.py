"""CAT-OBJETIVOS: migracion ADITIVA de la tabla de dias. NO se ha ejecutado.

Crea en el dataset de control, solo si falta, `objective_plan_calendars` (una fila por organizacion con la ruta de su tabla de dias). Solo `CREATE TABLE IF NOT EXISTS`:
nunca DROP, ALTER ni filas. Mientras no exista, la aplicacion no ofrece la opcion. No concede permisos: quien lea la tabla de dias sigue siendo la identidad de la aplicacion.
Dry-run por omision. Usa UNICAMENTE bdccenter@grupogranauto.mx.

    python scripts/migrate_objective_calendar.py                                  # dry-run
    python scripts/migrate_objective_calendar.py --apply --environment development|production
"""

import sys
from pathlib import Path

from _environment import control_dataset, environment_from_argv
from migrate_catalog_access_schema import token

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services import objective_plan_schema as schema  # noqa: E402 - modulo puro (sin configuracion ni clientes)

PROJECT = "base-maestra-gn"


def ddl(dataset: str) -> str:
    return f"CREATE TABLE IF NOT EXISTS `{PROJECT}.{dataset}.{schema.CALENDAR_TABLE}` ({schema.CALENDAR_COLUMNS})"


def main(argv) -> int:
    apply = "--apply" in argv
    statement = ddl(control_dataset(environment_from_argv(argv), apply, "migrate_objective_calendar"))
    print(statement)

    if not apply:
        print("Dry-run: no se abrio conexion ni se cambio nada.")
        return 0

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    client.query(statement).result()
    print("Listo.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
