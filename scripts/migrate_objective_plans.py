"""CAT-OBJETIVOS: migracion ADITIVA de los planes de objetivos. NO se ha ejecutado.

Crea, solo si faltan:
  * en el dataset de control: las tablas `objective_plan_*` (cabeceras y borradores, configuraciones, eventos, permisos, aprobadores, destinos);
  * en el dataset de planes: la bitacora publicada y sus vistas `__historial`, `__vigente` y `__periodos`.

Solo `CREATE ... IF NOT EXISTS`: nunca DROP, ALTER ni cambios de filas existentes. La unica excepcion es `--upgrade`, que agrega (`ADD COLUMN IF NOT EXISTS`) las
columnas que le falten a una bitacora creada antes de tenerlas y rehace sus vistas. NO crea datasets, NO toca IAM y no concede ningun permiso de la aplicacion.
Con `--organization <uuid>` agrega, si no existen, la fila que autoriza su destino de planes y la de control. Sin ellas ninguna organizacion puede crear planes.

Cada entorno tiene SU pareja de datasets (`TARGETS`); antes de enviar nada se comprueba que todas las referencias pertenezcan a ella.
Dry-run por omision: imprime y no abre conexion. Usa UNICAMENTE bdccenter@grupogranauto.mx.

    python scripts/migrate_objective_plans.py [--environment development]                               # dry-run
    python scripts/migrate_objective_plans.py --apply --environment development [--organization <uuid>]
    python scripts/migrate_objective_plans.py --apply --environment production [--organization <uuid>]
    python scripts/migrate_objective_plans.py --upgrade [--apply] --environment development|production
    (--project <p> crea o actualiza la bitacora en el proyecto de una organizacion que no es base-maestra-gn)
"""

import re
import sys
import uuid
from pathlib import Path
from typing import NamedTuple

from _environment import environment_from_argv
from migrate_catalog_access_schema import token

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services import objective_plan_schema as schema  # noqa: E402 - modulo puro (sin configuracion ni clientes)
from app.services.objective_plan import DESTINATION_PROJECT, PROPOSED_DATASET  # noqa: E402


class Target(NamedTuple):
    control: str
    plans: str


TARGETS = {
    "production": Target("catalog_manager", PROPOSED_DATASET),
    "development": Target("catalog_manager_dev", "int_objetivos_dev"),
}

_REFERENCE = re.compile(r"`([^`]*)`")


def seeds(environment: str) -> list[str]:
    control, plans = TARGETS[environment]
    prefix = f"{DESTINATION_PROJECT}.{control}"
    organizations = f"SELECT 1 FROM `{prefix}.organizaciones` WHERE organizacion_id = @organizacion AND activo = TRUE"
    destinations, controls = f"`{prefix}.{schema.METADATA_PREFIX}_destinations`", f"`{prefix}.{schema.METADATA_PREFIX}_control`"

    return [
        f"""
INSERT INTO {destinations} (organizacion_id, proyecto, dataset, activo, fecha_creacion)
SELECT organizacion_id, proyecto_bigquery, '{plans}', TRUE, CURRENT_TIMESTAMP()
FROM `{prefix}.organizaciones`
WHERE organizacion_id = @organizacion AND activo = TRUE
  AND NOT EXISTS (SELECT 1 FROM {destinations} WHERE organizacion_id = @organizacion AND dataset = '{plans}' AND activo = TRUE)
""",
        f"""
INSERT INTO {controls} (organizacion_id, revision, fecha_actualizacion)
SELECT @organizacion, 0, CURRENT_TIMESTAMP()
FROM (SELECT 1)
WHERE EXISTS ({organizations})
  AND NOT EXISTS (SELECT 1 FROM {controls} WHERE organizacion_id = @organizacion)
""",
    ]


def check_references(statements: list[str], environment: str, project: str = DESTINATION_PROJECT) -> None:
    """Bloqueo preventivo: toda referencia entre comillas invertidas es `proyecto.dataset.tabla` de la pareja del entorno."""

    target = TARGETS[environment]

    for statement in statements:
        found = _REFERENCE.findall(statement)
        allowed = {(DESTINATION_PROJECT, target.control), (DESTINATION_PROJECT, target.plans), (project, target.plans)}
        outside = [ref for ref in found if len(ref.split(".")) != 3 or tuple(ref.split(".")[:2]) not in allowed]

        if outside or not found:
            sys.exit(f"Referencia fuera de los destinos autorizados de {environment}: {outside or statement[:60]}. No se hizo nada.")


def plan(environment: str = "production", project: str = DESTINATION_PROJECT) -> list[str]:
    control, plans = TARGETS[environment]
    return schema.metadata_statements(control) + schema.statements(plans, project)


def apply_plan(client, environment: str, organization: str | None = None, project: str = DESTINATION_PROJECT) -> None:
    """Ejecuta contra `client`. No crea datasets: el de planes debe existir."""

    statements = plan(environment, project)
    rows = seeds(environment) if organization else []
    check_references(statements + rows, environment, project)
    client.get_dataset(f"{project}.{TARGETS[environment].plans}")

    for statement in statements:
        client.query(statement).result()

    if not rows:
        return

    from google.cloud import bigquery

    config = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("organizacion", "STRING", organization)])

    for statement in rows:          # una sola ejecucion a la vez: dos en paralelo podrian duplicar la fila
        client.query(statement, job_config=config).result()


def upgrade(client, environment: str, project: str = DESTINATION_PROJECT) -> None:
    """Las columnas nuevas de una bitacora ya creada y sus vistas."""

    statements = schema.upgrade_statements(TARGETS[environment].plans, project)
    check_references(statements, environment, project)

    for statement in statements:
        client.query(statement).result()


def organization_from_argv(argv) -> str | None:
    if "--organization" not in argv:
        return None

    try:
        return str(uuid.UUID(argv[argv.index("--organization") + 1]))
    except (IndexError, ValueError):
        sys.exit("--organization necesita el UUID de la organizacion. No se hizo nada.")


def environment_for(argv, apply: bool) -> str:
    requested = environment_from_argv(argv)

    if requested is not None and requested not in TARGETS:
        sys.exit(f"Entorno '{requested}' desconocido. No se hizo nada.")

    if apply and requested is None:
        sys.exit("Escribir exige --environment development o --environment production. No se hizo nada.")

    return requested or "production"


def main() -> None:
    apply = "--apply" in sys.argv
    environment = environment_for(sys.argv, apply)
    organization = organization_from_argv(sys.argv)
    project = sys.argv[sys.argv.index("--project") + 1] if "--project" in sys.argv else DESTINATION_PROJECT
    upgrading = "--upgrade" in sys.argv
    statements = schema.upgrade_statements(TARGETS[environment].plans, project) if upgrading else plan(environment, project) + (seeds(environment) if organization else [])
    check_references(statements, environment, project)

    print(f"Entorno: {environment} -> {DESTINATION_PROJECT} ({', '.join(TARGETS[environment])})")

    for statement in statements:
        print(statement + ";")

    if not apply:
        print("Dry-run: no se ejecuto nada.")
        return

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=DESTINATION_PROJECT, credentials=Credentials(token()))

    if upgrading:
        upgrade(client, environment, project)
    else:
        apply_plan(client, environment, organization, project)

    print("Hecho. Verificar tablas, vistas y la fila de destino antes de encender OBJECTIVE_PLANS_ENABLED.")


if __name__ == "__main__":
    main()
