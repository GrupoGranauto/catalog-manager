"""Perfil de usuario, catalogo de puestos y ultimo filtro (migracion ADITIVA).

Crea en `catalog_manager`, solo si faltan, las tablas `puestos`, `usuario_vista` y `usuario_perfil`, EN ESE ORDEN. `usuario_perfil` va al final porque su
existencia es lo que la aplicacion detecta para habilitar el perfil y el alta integral (cache de 60 s): si el proceso se interrumpe antes, la aplicacion sigue como
hasta ahora; nunca queda con perfiles disponibles y sin catalogo de puestos. Seguro e idempotente: solo `CREATE TABLE IF NOT EXISTS`; nunca DROP, ALTER ni inserta
filas (los puestos iniciales los carga, aparte y con autorizacion, scripts/seed_job_titles.py). Tras una interrupcion basta repetir el comando hasta ver
«Nada que hacer». Mientras no existan la aplicacion anuncia las funciones como no disponibles; crearlas no cambia nada mas. Usa UNICAMENTE
bdccenter@grupogranauto.mx. Sin `--environment production` no escribe en PRODUCCION (A-21); `development` opera sobre
`catalog_manager_dev`.

    python scripts/migrate_user_profile.py                                  # dry-run
    python scripts/migrate_user_profile.py --apply --environment development
    python scripts/migrate_user_profile.py --apply --environment production
"""

import sys

from _environment import control_dataset, environment_from_argv
from migrate_catalog_access_schema import describe, same_type, token

PROJECT = "base-maestra-gn"
DATASET = f"{PROJECT}.catalog_manager"

# La tabla que activa el modulo (la aplicacion la detecta con una consulta) se crea siempre la ultima.
ACTIVATING_TABLE = "usuario_perfil"

TABLES = {
    "puestos": (
        {
            "puesto_id": "STRING",
            "nombre": "STRING",
            "activo": "BOOL",
            "creado_por": "STRING",
            "fecha_creacion": "TIMESTAMP",
            "fecha_actualizacion": "TIMESTAMP",
        },
        ("puesto_id", "nombre", "activo"),
        "Catalogo global de puestos",
    ),
    "usuario_vista": (
        {
            "usuario_id": "STRING",
            "organizacion_id": "STRING",
            "catalogo_id": "STRING",
            "definicion": "STRING",
            "visto_en": "TIMESTAMP",
        },
        ("usuario_id", "catalogo_id", "definicion", "visto_en"),
        "Ultimo filtro de cada persona por organizacion y catalogo (vence tras una hora sin uso)",
    ),
    "usuario_perfil": (
        {
            "usuario_id": "STRING",
            "nombre": "STRING",
            "nombre_usuario": "STRING",
            "telefono": "STRING",
            "puesto_id": "STRING",
            "foto": "STRING",
            "foto_anterior": "STRING",
            "foto_anterior_expira": "STRING",
            "ultima_organizacion_id": "STRING",
            "cambio_correo_uid": "STRING",
            "cambio_correo_nuevo": "STRING",
            "cambio_correo_expira": "STRING",
            "borrado_solicitado_por": "STRING",
            "borrado_solicitado_en": "STRING",
            "borrado_etapa": "STRING",
            "borrado_uid": "STRING",
            "fecha_actualizacion": "TIMESTAMP",
        },
        ("usuario_id", "fecha_actualizacion"),
        "Perfil personal, nombre de usuario, referencias de fotografia privada y preferencias por usuario",
    ),
}


def ddl(name: str, dataset: str = DATASET) -> str:
    columns, required, description = TABLES[name]
    lines = ",\n".join(f"  {column} {kind}{' NOT NULL' if column in required else ''}" for column, kind in columns.items())

    return f'CREATE TABLE IF NOT EXISTS `{dataset}.{name}` (\n{lines}\n)\nOPTIONS (description = "{description}")'


def run(client, apply: bool, out=print, dataset: str = DATASET) -> dict:
    """Precheck de TODAS las tablas -> (aplicar) -> postcheck. Con apply=False no se ejecuta ninguna sentencia."""

    missing = []

    for name, (columns, _required, _description) in TABLES.items():
        current = describe(client, f"{dataset}.{name}")

        if current is None:
            missing.append(name)
            continue

        for column, kind in columns.items():
            if column not in current or not same_type(current[column], kind):
                sys.exit(f"{dataset}.{name} existe con un esquema distinto ({column}). Se detiene (no se altera una tabla existente).")

    # Invariante de orden: `usuario_perfil` nunca se crea antes que sus tablas auxiliares, aunque TABLES se reordene por error.
    missing = [name for name in missing if name != ACTIVATING_TABLE] + [name for name in missing if name == ACTIVATING_TABLE]
    statements = [ddl(name, dataset) for name in missing]

    if not statements:
        out("Nada que hacer: las tablas ya existen con el esquema esperado.")

        return {"statements": [], "applied": False}

    for statement in statements:
        out(statement)

    if not apply:
        out("Dry-run: no se ejecuto nada. Usa --apply --environment development|production.")

        return {"statements": statements, "applied": False}

    for name, statement in zip(missing, statements):
        if name == ACTIVATING_TABLE:
            for auxiliary in TABLES:
                if auxiliary != ACTIVATING_TABLE and describe(client, f"{dataset}.{auxiliary}") is None:
                    sys.exit(f"{dataset}.{auxiliary} no existe: no se crea {ACTIVATING_TABLE} sin sus tablas auxiliares. Se detiene.")

        client.query(statement).result()

        if describe(client, f"{dataset}.{name}") is None:
            sys.exit(f"{dataset}.{name} no aparece despues de crearla. Revisar.")

        out(f"Creada: {name}")

    out("Hecho.")

    return {"statements": statements, "applied": True}


def main() -> None:
    apply = "--apply" in sys.argv
    dataset = control_dataset(environment_from_argv(sys.argv), apply, "migrate_user_profile")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    run(bigquery.Client(project=PROJECT, credentials=Credentials(token())), apply, dataset=f"{PROJECT}.{dataset}")


if __name__ == "__main__":
    main()
