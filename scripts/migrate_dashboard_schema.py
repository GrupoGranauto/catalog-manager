"""Dashboard por organizacion (migracion ADITIVA): favoritos / catalogos frecuentes y descripcion funcional de los campos.

Crea, solo si faltan:
  * `preferencias_catalogo` (favorito, usos, ultimo uso y accesos de los ultimos 30 dias por persona, organizacion y catalogo; la columna `accesos` se agrega a una tabla ya creada), y
  * la columna `catalogos_campos.descripcion` (STRING NULLABLE).

Seguro e idempotente: solo `CREATE TABLE IF NOT EXISTS` y `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`; nunca DROP, DELETE ni inserta filas. Mientras no se ejecuta, la aplicacion
anuncia los favoritos como no disponibles y las descripciones no se guardan; el resto funciona igual. Usa UNICAMENTE bdccenter@grupogranauto.mx. Sin
`--environment production` no escribe en PRODUCCION (A-21); `development` opera sobre `catalog_manager_dev`.

    python scripts/migrate_dashboard_schema.py                                  # dry-run
    python scripts/migrate_dashboard_schema.py --apply --environment development
    python scripts/migrate_dashboard_schema.py --apply --environment production
"""

import sys

from _environment import control_dataset, environment_from_argv
from migrate_catalog_access_schema import describe, same_type, token

PROJECT = "base-maestra-gn"
DATASET = f"{PROJECT}.catalog_manager"

PREFERENCES = "preferencias_catalogo"
PREFERENCE_COLUMNS = {
    "usuario_id": "STRING",
    "organizacion_id": "STRING",
    "catalogo_id": "STRING",
    "favorito": "BOOL",
    "usos": "INT64",
    "ultimo_uso": "TIMESTAMP",
    "fecha_actualizacion": "TIMESTAMP",
    "accesos": "STRING",                       # arreglo JSON de marcas de tiempo de los ultimos 30 dias (ventana movil de los frecuentes)
}
LATE_COLUMNS = ("accesos",)                    # agregadas despues de la primera version: una tabla existente sin ellas se completa con ALTER (aditivo)
PREFERENCE_REQUIRED = ("usuario_id", "organizacion_id", "catalogo_id")
PREFERENCE_DESCRIPTION = "Favoritos y uso de catalogos por persona y organizacion (entre dispositivos)"

FIELDS_TABLE, DESCRIPTION_COLUMN, DESCRIPTION_TYPE = "catalogos_campos", "descripcion", "STRING"


def preferences_ddl(dataset: str = DATASET) -> str:
    lines = ",\n".join(f"  {column} {kind}{' NOT NULL' if column in PREFERENCE_REQUIRED else ''}" for column, kind in PREFERENCE_COLUMNS.items())

    return f'CREATE TABLE IF NOT EXISTS `{dataset}.{PREFERENCES}` (\n{lines}\n)\nOPTIONS (description = "{PREFERENCE_DESCRIPTION}")'


def description_ddl(dataset: str = DATASET) -> str:
    return f"ALTER TABLE `{dataset}.{FIELDS_TABLE}` ADD COLUMN IF NOT EXISTS {DESCRIPTION_COLUMN} {DESCRIPTION_TYPE}"


def preferences_column_ddl(column: str, dataset: str = DATASET) -> str:
    return f"ALTER TABLE `{dataset}.{PREFERENCES}` ADD COLUMN IF NOT EXISTS {column} {PREFERENCE_COLUMNS[column]}"


def run(client, apply: bool, out=print, dataset: str = DATASET) -> dict:
    """Precheck -> (aplicar) -> postcheck. Con apply=False no se ejecuta ninguna sentencia."""

    statements = []
    current = describe(client, f"{dataset}.{PREFERENCES}")

    if current is None:
        statements.append(preferences_ddl(dataset))
    else:
        for column, kind in PREFERENCE_COLUMNS.items():
            if column in LATE_COLUMNS and column not in current:
                statements.append(preferences_column_ddl(column, dataset))
            elif column not in current or not same_type(current[column], kind):
                sys.exit(f"{dataset}.{PREFERENCES} existe con un esquema distinto ({column}). Se detiene (no se altera una tabla existente).")

    fields = describe(client, f"{dataset}.{FIELDS_TABLE}")

    if fields is None:
        sys.exit(f"{dataset}.{FIELDS_TABLE} no existe. Se detiene.")

    if DESCRIPTION_COLUMN in fields:
        if not same_type(fields[DESCRIPTION_COLUMN], DESCRIPTION_TYPE):
            sys.exit(f"{FIELDS_TABLE}.{DESCRIPTION_COLUMN} ya existe con el tipo {fields[DESCRIPTION_COLUMN]}. Se detiene.")
    else:
        statements.append(description_ddl(dataset))

    if not statements:
        out("Nada que hacer: la tabla y la columna ya existen con el esquema esperado.")

        return {"statements": [], "applied": False}

    for statement in statements:
        out(statement)

    if not apply:
        out("Dry-run: no se ejecuto nada. Usa --apply --environment development|production.")

        return {"statements": statements, "applied": False}

    for statement in statements:
        client.query(statement).result()

    if describe(client, f"{dataset}.{PREFERENCES}") is None or DESCRIPTION_COLUMN not in (describe(client, f"{dataset}.{FIELDS_TABLE}") or {}):
        sys.exit("El resultado no aparece despues de la migracion. Revisar.")

    out("Hecho.")

    return {"statements": statements, "applied": True}


def main() -> None:
    apply = "--apply" in sys.argv
    dataset = control_dataset(environment_from_argv(sys.argv), apply, "migrate_dashboard_schema")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    run(bigquery.Client(project=PROJECT, credentials=Credentials(token())), apply, dataset=f"{PROJECT}.{dataset}")


if __name__ == "__main__":
    main()
