"""Modelo de acceso por catalogo y metadata de organizacion (migracion ADITIVA, sin cambiar la autorizacion de produccion).

Crea en `catalog_manager`, solo si faltan:

  * `usuario_catalogo`        catalogos que puede usar un VIEWER/EDITOR dentro de una organizacion (el rol sigue en `usuario_organizacion`).
  * `organizacion_dominios`   dominios de correo reconocidos por organizacion (un dominio NO concede acceso).
  * `organizaciones.logo_ruta` (STRING NULLABLE) referencia interna al logo en el FTPS; nunca contiene el archivo.

Seguro e idempotente: solo `CREATE TABLE IF NOT EXISTS` y `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`; nunca DROP, CREATE OR REPLACE ni
TRUNCATE, no inserta filas y no modifica las existentes. Con las tablas nuevas vacias NADA cambia en runtime: ninguna ruta las lee todavia.
Usa UNICAMENTE bdccenter@grupogranauto.mx. Opera sobre PRODUCCION: escribir exige `--environment production` (A-21).

    python scripts/migrate_catalog_access_schema.py                                  # dry-run
    python scripts/migrate_catalog_access_schema.py --apply --environment production
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv, require_environment

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
DATASET = f"{PROJECT}.catalog_manager"

ORGANIZATIONS = f"{DATASET}.organizaciones"
USER_ORGANIZATION = f"{DATASET}.usuario_organizacion"
LOGO_COLUMN, LOGO_TYPE = "logo_ruta", "STRING"

TABLES = {
    f"{DATASET}.usuario_catalogo": (
        {
            "usuario_catalogo_id": "STRING",
            "usuario_id": "STRING",
            "organizacion_id": "STRING",
            "catalogo_id": "STRING",
            "activo": "BOOL",
            "creado_por": "STRING",
            "fecha_creacion": "TIMESTAMP",
            "fecha_actualizacion": "TIMESTAMP",
        },
        "Catalogos autorizados por usuario (VIEWER/EDITOR); ADMIN y SUPER_ADMIN no los necesitan. Unico logico: usuario_id + organizacion_id + catalogo_id",
    ),
    f"{DATASET}.organizacion_dominios": (
        {
            "organizacion_dominio_id": "STRING",
            "organizacion_id": "STRING",
            "dominio": "STRING",
            "activo": "BOOL",
            "principal": "BOOL",
            "creado_por": "STRING",
            "fecha_creacion": "TIMESTAMP",
            "fecha_actualizacion": "TIMESTAMP",
        },
        "Dominios de correo reconocidos por organizacion (normalizados, sin @ ni protocolo). Un dominio valido no concede acceso",
    ),
}

NULLABLE = {"creado_por", "fecha_actualizacion"}


def ddl(table: str) -> str:
    columns, description = TABLES[table]
    lines = [f"  {name} {kind}{'' if name in NULLABLE else ' NOT NULL'}" for name, kind in columns.items()]

    return f"CREATE TABLE IF NOT EXISTS `{table}` (\n" + ",\n".join(lines) + f"\n)\nOPTIONS (description = \"{description}\")"


def token(run=subprocess.run, which=shutil.which) -> str:
    gcloud = which("gcloud") or which("gcloud.cmd")
    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def describe(client, table: str) -> dict | None:
    """{columna: tipo} de la tabla, o None si no existe."""

    from google.api_core.exceptions import NotFound

    try:
        return {field.name: field.field_type for field in client.get_table(table).schema}
    except NotFound:
        return None


TYPE_ALIASES = {"BOOLEAN": "BOOL", "INTEGER": "INT64", "FLOAT": "FLOAT64"}


def same_type(found: str, wanted: str) -> bool:
    """La API de BigQuery informa los nombres historicos (BOOLEAN, INTEGER); el DDL usa BOOL, INT64."""

    return TYPE_ALIASES.get(found, found) == TYPE_ALIASES.get(wanted, wanted)


def plan(existing: dict) -> list[str]:
    """Sentencias que faltan. `existing`: {tabla: {columna: tipo} | None}. Aborta si algo existe con un tipo distinto."""

    statements = []

    for table, (columns, _) in TABLES.items():
        current = existing.get(table)

        if current is None:
            statements.append(ddl(table))
            continue

        for name, kind in columns.items():
            if name not in current:
                sys.exit(f"{table} existe pero le falta {name}. Se detiene (no se altera una tabla existente).")

            if not same_type(current[name], kind):
                sys.exit(f"{table}.{name} ya existe con el tipo {current[name]}. Se detiene.")

    organizations = existing.get(ORGANIZATIONS)

    if organizations is None:
        sys.exit(f"{ORGANIZATIONS} no existe. Se detiene.")

    if LOGO_COLUMN in organizations:
        if not same_type(organizations[LOGO_COLUMN], LOGO_TYPE):
            sys.exit(f"{LOGO_COLUMN} ya existe con el tipo {organizations[LOGO_COLUMN]}. Se detiene.")
    else:
        statements.append(f"ALTER TABLE `{ORGANIZATIONS}` ADD COLUMN IF NOT EXISTS {LOGO_COLUMN} {LOGO_TYPE}")

    return statements


def count(client, table: str) -> int:
    return int(list(client.query(f"SELECT COUNT(*) AS n FROM `{table}`").result())[0]["n"])


def assignments(client) -> dict:
    row = list(
        client.query(
            f"SELECT COUNTIF(activo AND rol = 'ADMIN') AS admin, COUNTIF(activo AND rol = 'EDITOR') AS editor, "
            f"COUNTIF(activo AND rol = 'VIEWER') AS viewer FROM `{USER_ORGANIZATION}`"
        ).result()
    )[0]

    return {"ADMIN": int(row["admin"]), "EDITOR": int(row["editor"]), "VIEWER": int(row["viewer"])}


def run(client, apply: bool, out=print) -> dict:
    """Precheck -> (aplicar) -> postcheck. Con apply=False no se ejecuta ninguna sentencia."""

    existing = {table: describe(client, table) for table in (*TABLES, ORGANIZATIONS)}
    before = {"organizaciones": count(client, ORGANIZATIONS), "asignaciones": assignments(client)}

    out("PRECHECK")
    for table in TABLES:
        out(f"  {table}: exists={existing[table] is not None} action={'none' if existing[table] is not None else 'CREATE'}")
    logo_exists = LOGO_COLUMN in existing[ORGANIZATIONS]
    out(f"  {ORGANIZATIONS}.{LOGO_COLUMN}: exists={logo_exists} action={'none' if logo_exists else 'ADD COLUMN'}")

    statements = plan(existing)

    for statement in statements:
        out(statement)

    if not statements:
        out("Nada que hacer: el esquema ya esta completo.")
    elif not apply:
        out("Dry-run: no se ejecuto nada. Usa --apply --environment production.")
    else:
        for statement in statements:
            client.query(statement).result()

        out("Hecho.")

    report = {"statements": statements, "applied": bool(statements) and apply, "before": before}

    if apply or not statements:
        after_columns = {table: describe(client, table) for table in (*TABLES, ORGANIZATIONS)}
        after = {"organizaciones": count(client, ORGANIZATIONS), "asignaciones": assignments(client)}

        report["after"] = after
        report["rows"] = {table: count(client, table) for table in TABLES}
        report["schema"] = after_columns
        report["preserved"] = all(name in after_columns[ORGANIZATIONS] for name in existing[ORGANIZATIONS])

        out("POSTCHECK")
        for table in TABLES:
            out(f"  {table}: exists={after_columns[table] is not None} rows={report['rows'][table]} columns={list(after_columns[table])}")
        out(f"  organizaciones: filas antes={before['organizaciones']} despues={after['organizaciones']} "
            f"logo_ruta={LOGO_COLUMN in after_columns[ORGANIZATIONS]} columnas_previas_conservadas={report['preserved']}")
        out(f"  asignaciones antes={before['asignaciones']} despues={after['asignaciones']}")

    return report


def main() -> None:
    apply = "--apply" in sys.argv
    require_environment(environment_from_argv(sys.argv), apply, "migrate_catalog_access_schema.py")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    run(bigquery.Client(project=PROJECT, credentials=Credentials(token())), apply)


if __name__ == "__main__":
    main()
