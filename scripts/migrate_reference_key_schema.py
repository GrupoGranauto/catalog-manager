"""CAT-LOOKUP, etapa 1: metadata de llaves de referencia. Agrega, SOLO si faltan:

  * `catalogos_campos.clave_referencia` BOOL NULLABLE   (TRUE = llave declarada; FALSE = retirada pero reservada; NULL = nunca fue llave)
  * `catalogos_campos.referencia`       JSON NULLABLE   (contrato `referencia` v1 de un campo REFERENCIA; etapas 2+)
  * `catalogos.proteccion_estado`       STRING NULLABLE (ADR-LK-002: NULL | ACTIVANDO | PROTEGIDO; ver scripts/activate_reference_protection.py)
  * `catalogos.conserva_bajas`          BOOL NULLABLE   (opcion «Conservar registros dados de baja»; NULL = no. NO se activa en ningun catalogo existente)
  * `catalogos.campo_fecha_inicio`      STRING NULLABLE (historico automatico: nombre del campo de fecha inicial; NULL = historico de siempre)
  * tabla `catalog_reference_reservations` (reservas permanentes de valores de llave: una llave nunca se reutiliza)

Seguro e idempotente: solo `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` y `CREATE TABLE IF NOT EXISTS`. No actualiza, no borra, no recrea ni toca filas, ni las tablas fisicas de los catalogos
(no agrega columnas `_activo` / `_fecha_baja`: eso es de la tarea de estado de Normales y exige autorizacion por catalogo). Si una columna existe con otro tipo, se detiene sin hacer nada.
Las tablas de control `ref_ctl_*` NO las crea este script: se crean al declarar la primera llave (creacion idempotente del servicio).

Usa UNICAMENTE bdccenter@grupogranauto.mx. Requiere `--environment` siempre y es dry-run por defecto. Produccion exige ademas `--allow-production` y el plan debe ser un subconjunto exacto de
`PRODUCTION_STATEMENTS` (constantes escritas aparte de plan()).

    python scripts/migrate_reference_key_schema.py --environment development                           # dry-run DEV
    python scripts/migrate_reference_key_schema.py --apply --environment development
    python scripts/migrate_reference_key_schema.py --environment production --allow-production          # dry-run PROD
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
RESERVATIONS = "catalog_reference_reservations"

# (tabla, columna, tipo) en el orden en que se planifican. `proteccion_estado` va PRIMERO: la aplicacion detecta la metadata migrada por `clave_referencia`, asi que cuando esa columna
# aparece la de proteccion ya existe.
COLUMNS = (
    ("catalogos", "proteccion_estado", "STRING"),
    ("catalogos_campos", "clave_referencia", "BOOL"),
    ("catalogos_campos", "referencia", "JSON"),
    ("catalogos", "conserva_bajas", "BOOL"),
    ("catalogos", "campo_fecha_inicio", "STRING"),
)
# BigQuery informa BOOL como BOOLEAN en el esquema de la API.
TYPE_ALIASES = {"BOOLEAN": "BOOL"}

RESERVATIONS_COLUMNS = (
    "catalogo_id STRING NOT NULL, campo_id STRING NOT NULL, llave_normalizada STRING NOT NULL, entidad STRING NOT NULL, reservada_en TIMESTAMP NOT NULL"
)
# Agrupada por catalogo: las lecturas de reservas filtran SIEMPRE por catalogo_id (costo acotado al catalogo, no a la tabla completa).
RESERVATIONS_OPTIONS = "CLUSTER BY catalogo_id OPTIONS(description = 'No eliminar: reservas de llaves de referencia de Catalog Manager', labels = [('purpose', 'cat-lookup-reservations')])"

DATASETS = {"development": "catalog_manager_dev"}
PRODUCTION_DATASET = "catalog_manager"


def _statements_for(dataset: str) -> list[str]:
    base = f"{PROJECT}.{dataset}"

    return [f"ALTER TABLE `{base}.{table}` ADD COLUMN IF NOT EXISTS {column} {kind}" for table, column, kind in COLUMNS] + [
        f"CREATE TABLE IF NOT EXISTS `{base}.{RESERVATIONS}` ({RESERVATIONS_COLUMNS}) {RESERVATIONS_OPTIONS}",
    ]


# Los UNICOS DDL permitidos en produccion, escritos aparte de plan(): si plan() cambiara, la guarda de main() lo detiene.
PRODUCTION_STATEMENTS = (
    "ALTER TABLE `base-maestra-gn.catalog_manager.catalogos` ADD COLUMN IF NOT EXISTS proteccion_estado STRING",
    "ALTER TABLE `base-maestra-gn.catalog_manager.catalogos_campos` ADD COLUMN IF NOT EXISTS clave_referencia BOOL",
    "ALTER TABLE `base-maestra-gn.catalog_manager.catalogos_campos` ADD COLUMN IF NOT EXISTS referencia JSON",
    "ALTER TABLE `base-maestra-gn.catalog_manager.catalogos` ADD COLUMN IF NOT EXISTS conserva_bajas BOOL",
    "ALTER TABLE `base-maestra-gn.catalog_manager.catalogos` ADD COLUMN IF NOT EXISTS campo_fecha_inicio STRING",
    "CREATE TABLE IF NOT EXISTS `base-maestra-gn.catalog_manager.catalog_reference_reservations` (" + RESERVATIONS_COLUMNS + ") " + RESERVATIONS_OPTIONS,
)


def resolve_dataset(environment, allow_production: bool = False) -> str:
    if environment is None:
        sys.exit("Indica el entorno con --environment development|production. No se hace nada.")

    if environment == "production":
        if not allow_production:
            sys.exit("Produccion exige --allow-production explicito (ni siquiera el dry-run se hace sin el). No se hace nada.")

        return PRODUCTION_DATASET

    if environment not in DATASETS:
        sys.exit(f"Entorno '{environment}' no valido: development o production. No se hace nada.")

    return DATASETS[environment]


def token(run=subprocess.run, which=shutil.which) -> str:
    gcloud = which("gcloud") or which("gcloud.cmd")
    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def plan(dataset: str, schemas: dict, reservations_exists: bool) -> list[str]:
    """Sentencias que faltan. `schemas` = {tabla: {columna: tipo}} de `catalogos_campos` y `catalogos`. Una columna con otro tipo detiene TODO (no se ejecuta nada)."""

    for table, column, kind in COLUMNS:
        current = schemas.get(table, {}).get(column)

        if current is not None and TYPE_ALIASES.get(current.upper(), current.upper()) != kind:
            sys.exit(f"{table}.{column} ya existe con el tipo {current}. Se detiene sin hacer nada.")

    candidates = _statements_for(dataset)
    statements = []

    for (table, column, _kind), statement in zip(COLUMNS, candidates):
        if column not in schemas.get(table, {}):
            statements.append(statement)

    if not reservations_exists:
        statements.append(candidates[-1])

    return statements


def guard_production(statements: list[str]) -> None:
    if any(statement not in PRODUCTION_STATEMENTS for statement in statements):
        sys.exit("El plan de produccion no es exactamente el DDL aditivo esperado. Se detiene sin ejecutar nada.")


def main(argv=None, client_factory=None, apply_runner=None) -> list[str]:
    """`client_factory` y `apply_runner` existen solo para las pruebas (BigQuery simulado). Devuelve las sentencias planificadas."""

    argv = list(sys.argv if argv is None else argv)
    apply = "--apply" in argv
    environment = environment_from_argv(argv)
    dataset = resolve_dataset(environment, "--allow-production" in argv)
    base = f"{PROJECT}.{dataset}"

    # Solo datos no secretos: nunca credenciales.
    print(f"Entorno: {environment} -> project={PROJECT} dataset={dataset}")

    if client_factory is None:
        from google.cloud import bigquery
        from google.oauth2.credentials import Credentials

        client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    else:
        client = client_factory()

    from google.api_core.exceptions import NotFound

    schemas = {table: {f.name: f.field_type for f in client.get_table(f"{base}.{table}").schema} for table in ("catalogos_campos", "catalogos")}

    try:
        client.get_table(f"{base}.{RESERVATIONS}")
        reservations_exists = True
    except NotFound:
        reservations_exists = False

    for table, column, _kind in COLUMNS:
        current = schemas[table].get(column)
        print(f"current: {table}.{column} {'PRESENT ' + current if current else 'ABSENT'}")

    print(f"current: {RESERVATIONS} {'PRESENT' if reservations_exists else 'ABSENT'}")

    statements = plan(dataset, schemas, reservations_exists)

    if environment == "production":
        guard_production(statements)

    if not statements:
        print("Nada que hacer: la metadata ya esta migrada.")
        return statements

    for statement in statements:
        print(f"  {statement}")

    if not apply:
        print(f"Dry-run: no se ejecuto nada. Usa --apply --environment {environment}" + (" --allow-production." if environment == "production" else "."))
        return statements

    run = apply_runner or (lambda sql: client.query(sql).result())

    for statement in statements:
        run(statement)

    print("Hecho.")

    return statements


if __name__ == "__main__":
    main()
