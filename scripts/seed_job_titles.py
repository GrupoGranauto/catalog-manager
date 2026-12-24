"""Carga inicial e idempotente del catalogo global de puestos (`catalog_manager.puestos`). PROPUESTA: los textos esperan la aprobacion del Owner.

Solo agrega los puestos que faltan (la comparacion no distingue mayusculas ni espacios repetidos), nunca modifica ni da de baja uno existente, nunca DROP/ALTER. Repetirlo no
duplica nada: el identificador de cada puesto es determinista (UUID5 del nombre normalizado) y cada alta usa el mismo bloqueo transaccional que la aplicacion.
Requiere que `puestos` ya exista (scripts/migrate_user_profile.py). Un puesto es solo una etiqueta: no concede ningun permiso. La aplicacion no registra auditoria
de estas altas (el actor queda en `creado_por`).

Que NO hace: no toca usuarios, perfiles, organizaciones ni permisos; no habilita el alta (la habilita tener al menos un puesto activo, de modo que debe ejecutarse
solo cuando se decidio la alternativa de fotografia; ver el plan B1). Usa UNICAMENTE bdccenter@grupogranauto.mx. Sin `--environment production` no escribe en
PRODUCCION (A-21); `development` opera sobre `catalog_manager_dev`.

    python scripts/seed_job_titles.py                                              # dry-run: lista lo que agregaria
    python scripts/seed_job_titles.py --apply --confirm-approved-titles --environment development
    python scripts/seed_job_titles.py --apply --confirm-approved-titles --environment production
"""

import sys
import unicodedata
import uuid

from _environment import control_dataset, environment_from_argv
from migrate_catalog_access_schema import describe, same_type, token

PROJECT = "base-maestra-gn"
DATASET = f"{PROJECT}.catalog_manager"
ACTOR = "script:seed_job_titles"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "catalog-manager/puestos")

# PROPUESTA CORREGIDA (2026-12-18), NO APROBADA. Un puesto es una funcion laboral, no un rol de acceso: ADMIN, EDITOR, VIEWER y SUPER_ADMIN se asignan
# aparte (usuario_organizacion / configuracion) y no deben duplicarse aqui. El Owner debe validar o reemplazar estos textos antes de cualquier carga;
# la carga inicial preferida es por la pantalla de Puestos (deja auditoria) y este script queda sin ejecutar.
PROPOSED_TITLES = (
    "Analista de catálogos",
    "Coordinador de catálogos",
    "Responsable de datos",
    "Gerente",
)

EXPECTED = {"puesto_id": "STRING", "nombre": "STRING", "activo": "BOOL", "creado_por": "STRING", "fecha_creacion": "TIMESTAMP", "fecha_actualizacion": "TIMESTAMP"}
MAX_TITLE_LENGTH = 80     # igual que app.services.job_titles.MAX_TITLE_LENGTH


def normalize(name: str) -> str:
    """Sin espacios repetidos ni de los extremos y en minusculas (casefold): la unicidad de la aplicacion no distingue mayusculas."""

    return " ".join(str(name).split()).casefold()


def title_id(name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, normalize(name)))


def clean(name: str) -> str:
    text = " ".join(str(name).split())

    if not text or len(text) > MAX_TITLE_LENGTH or any(unicodedata.category(char).startswith("C") for char in text):
        sys.exit(f"Puesto no valido (1 a {MAX_TITLE_LENGTH} caracteres, sin caracteres de control): {name!r}")

    return text


def insert_statement(dataset: str) -> str:
    table = f"`{dataset}.puestos`"

    # Mismo bloqueo transaccional que JobTitleRepository.save: dos ejecuciones simultaneas no pueden duplicar el nombre.
    return f"""
    BEGIN
      BEGIN TRANSACTION;
      DELETE FROM {table} WHERE FALSE;
      IF NOT EXISTS (SELECT 1 FROM {table} WHERE LOWER(nombre) = LOWER(@nombre) OR puesto_id = @puesto_id) THEN
        INSERT INTO {table} (puesto_id, nombre, activo, creado_por, fecha_creacion, fecha_actualizacion)
        VALUES (@puesto_id, @nombre, TRUE, @actor, CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP());
      END IF;
      COMMIT TRANSACTION;
    EXCEPTION WHEN ERROR THEN
      ROLLBACK TRANSACTION;
      RAISE;
    END
    """


def existing_names(client, dataset: str) -> set[str]:
    """Nombres actuales, leidos con `list_rows` (API de datos, sin trabajo de consulta)."""

    return {normalize(row["nombre"]) for row in client.list_rows(f"{dataset}.puestos")}


def run(client, apply: bool, out=print, dataset: str = DATASET, titles=PROPOSED_TITLES) -> dict:
    """Precheck del esquema y de los nombres -> (aplicar) -> postcheck. Con apply=False no se ejecuta ninguna sentencia."""

    current = describe(client, f"{dataset}.puestos")

    if current is None:
        sys.exit(f"{dataset}.puestos no existe: ejecuta antes scripts/migrate_user_profile.py. Se detiene.")

    for column, kind in EXPECTED.items():
        if column not in current or not same_type(current[column], kind):
            sys.exit(f"{dataset}.puestos tiene un esquema distinto ({column}). Se detiene.")

    wanted = [clean(title) for title in titles]

    if len({normalize(title) for title in wanted}) != len(wanted):
        sys.exit("La lista de puestos repite un nombre. Se detiene.")

    present = existing_names(client, dataset)
    missing = [title for title in wanted if normalize(title) not in present]

    if not missing:
        out("Nada que hacer: los puestos ya existen.")

        return {"missing": [], "applied": False}

    for title in missing:
        out(f"Agregaria: {title}")

    if not apply:
        out("Dry-run: no se ejecuto nada. Usa --apply --confirm-approved-titles --environment development|production.")

        return {"missing": missing, "applied": False}

    from google.cloud import bigquery

    statement = insert_statement(dataset)

    for title in missing:
        client.query(statement, job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ScalarQueryParameter("nombre", "STRING", title),
            bigquery.ScalarQueryParameter("puesto_id", "STRING", title_id(title)),
            bigquery.ScalarQueryParameter("actor", "STRING", ACTOR),
        ])).result()

    after = existing_names(client, dataset)
    still = [title for title in missing if normalize(title) not in after]

    if still:
        sys.exit(f"No aparecen despues de agregarlos: {', '.join(still)}. Revisar.")

    out("Hecho.")

    return {"missing": missing, "applied": True}


def main() -> None:
    apply = "--apply" in sys.argv

    if apply and "--confirm-approved-titles" not in sys.argv:
        sys.exit("Escribir exige --confirm-approved-titles (los textos son una propuesta hasta que el Owner los apruebe). No se hace nada.")

    dataset = control_dataset(environment_from_argv(sys.argv), apply, "seed_job_titles")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    run(bigquery.Client(project=PROJECT, credentials=Credentials(token())), apply, dataset=f"{PROJECT}.{dataset}")


if __name__ == "__main__":
    main()
