"""Conjuntos de filtros guardados (migracion ADITIVA).

Crea en `catalog_manager`, solo si falta, la tabla `filtros_guardados`. Seguro e idempotente: solo `CREATE TABLE IF NOT EXISTS`; nunca DROP, ALTER ni inserta filas.
Mientras la tabla no exista la aplicacion anuncia la funcion como no disponible; crearla no cambia nada mas. Usa UNICAMENTE bdccenter@grupogranauto.mx. Opera sobre
PRODUCCION: escribir exige `--environment production` (A-21).

    python scripts/migrate_saved_filters.py                                  # dry-run
    python scripts/migrate_saved_filters.py --apply --environment production
"""

import sys

from _environment import environment_from_argv, require_environment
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


def run(client, apply: bool, out=print) -> dict:
    """Precheck -> (aplicar) -> postcheck. Con apply=False no se ejecuta ninguna sentencia."""

    current = describe(client, TABLE)

    if current is not None:
        for name, kind in COLUMNS.items():
            if name not in current or not same_type(current[name], kind):
                sys.exit(f"{TABLE} existe con un esquema distinto ({name}). Se detiene (no se altera una tabla existente).")

        out("Nada que hacer: la tabla ya existe con el esquema esperado.")

        return {"statements": [], "applied": False}

    statement = ddl(TABLE)
    out(statement)

    if not apply:
        out("Dry-run: no se ejecuto nada. Usa --apply --environment production.")

        return {"statements": [statement], "applied": False}

    client.query(statement).result()

    if describe(client, TABLE) is None:
        sys.exit(f"{TABLE} no aparece despues de crearla. Revisar.")

    out("Hecho.")

    return {"statements": [statement], "applied": True}


def main() -> None:
    apply = "--apply" in sys.argv
    require_environment(environment_from_argv(sys.argv), apply, "migrate_saved_filters")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    run(bigquery.Client(project=PROJECT, credentials=Credentials(token())), apply)


if __name__ == "__main__":
    main()
