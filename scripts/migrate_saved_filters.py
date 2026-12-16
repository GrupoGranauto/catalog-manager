"""Conjuntos de filtros guardados (migracion ADITIVA).

Crea en `catalog_manager`, solo si falta, la tabla `filtros_guardados`. Seguro e idempotente: solo `CREATE TABLE IF NOT EXISTS`; nunca DROP, ALTER ni inserta filas.
Mientras la tabla no exista la aplicacion anuncia la funcion como no disponible; crearla no cambia nada mas. Usa UNICAMENTE bdccenter@grupogranauto.mx. Opera sobre
PRODUCCION: escribir exige `--environment production` (A-21); `development` opera sobre `catalog_manager_dev`.

    python scripts/migrate_saved_filters.py                                  # dry-run
    python scripts/migrate_saved_filters.py --apply --environment development
    python scripts/migrate_saved_filters.py --apply --environment production
"""

import sys

from _environment import control_dataset, environment_from_argv
from migrate_catalog_access_schema import describe, same_type, token

PROJECT = "base-maestra-gn"
TABLE = f"{PROJECT}.catalog_manager.filtros_guardados"

COLUMNS = {
    "filtro_id": "STRING",
    "organizacion_id": "STRING",
    "catalogo_id": "STRING",
    "usuario_id": "STRING",
    "alcance": "STRING",
    "nombre": "STRING",
    "definicion": "STRING",
    "predeterminado": "BOOL",
    "activo": "BOOL",
    "fecha_creacion": "TIMESTAMP",
    "fecha_actualizacion": "TIMESTAMP",
}


def ddl(table: str) -> str:
    lines = ",\n".join(f"  {name} {kind} NOT NULL" for name, kind in COLUMNS.items())

    return (
        f"CREATE TABLE IF NOT EXISTS `{table}` (\n{lines}\n)\n"
        'OPTIONS (description = "Filtros guardados por catalogo: predeterminado del catalogo y conjuntos personales")'
    )


def run(client, apply: bool, out=print, table: str = TABLE) -> dict:
    """Precheck -> (aplicar) -> postcheck. Con apply=False no se ejecuta ninguna sentencia."""

    current = describe(client, table)

    if current is not None:
        for name, kind in COLUMNS.items():
            if name not in current or not same_type(current[name], kind):
                sys.exit(f"{table} existe con un esquema distinto ({name}). Se detiene (no se altera una tabla existente).")

        out("Nada que hacer: la tabla ya existe con el esquema esperado.")

        return {"statements": [], "applied": False}

    statement = ddl(table)
    out(statement)

    if not apply:
        out("Dry-run: no se ejecuto nada. Usa --apply --environment development|production.")

        return {"statements": [statement], "applied": False}

    client.query(statement).result()

    if describe(client, table) is None:
        sys.exit(f"{table} no aparece despues de crearla. Revisar.")

    out("Hecho.")

    return {"statements": [statement], "applied": True}


def main() -> None:
    apply = "--apply" in sys.argv
    dataset = control_dataset(environment_from_argv(sys.argv), apply, "migrate_saved_filters")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    run(bigquery.Client(project=PROJECT, credentials=Credentials(token())), apply, table=f"{PROJECT}.{dataset}.filtros_guardados")


if __name__ == "__main__":
    main()
