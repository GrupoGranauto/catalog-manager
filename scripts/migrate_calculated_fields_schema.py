"""Campos calculados: agrega `catalogos_campos.calculo` (JSON NULLABLE), donde se guarda la formula normalizada de un campo calculado (NULL = campo normal).

Seguro e idempotente: solo `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`; no borra, no recrea ni toca filas. Si la columna ya existe con otro tipo se detiene.
Usa UNICAMENTE bdccenter@grupogranauto.mx. Requiere `--environment` siempre y es dry-run por defecto.

  * development -> base-maestra-gn.catalog_manager_dev.catalogos_campos
  * production  -> base-maestra-gn.catalog_manager.catalogos_campos, SOLO con `--allow-production` explicito (sin el, se niega incluso en dry-run). Aplicar ademas exige `--apply`.
    El destino de produccion es una constante fija (proyecto, dataset y tabla); antes de cualquier DDL se imprime proyecto / dataset / tabla / columna / tipo / modo, y si el plan no es
    exactamente el unico ALTER aditivo esperado, se detiene.

El servicio no necesita esta columna mientras CALCULATED_FIELDS_ENABLED este apagada (valor por defecto): con la bandera apagada nunca la lee ni la escribe.

    python scripts/migrate_calculated_fields_schema.py --environment development                           # dry-run DEV
    python scripts/migrate_calculated_fields_schema.py --apply --environment development
    python scripts/migrate_calculated_fields_schema.py --environment production --allow-production          # dry-run PROD
    python scripts/migrate_calculated_fields_schema.py --apply --environment production --allow-production  # aplica en PROD (requiere autorizacion de promocion)
"""

import shutil
import subprocess
import sys

from _environment import environment_from_argv

ACCOUNT = "bdccenter@grupogranauto.mx"
PROJECT = "base-maestra-gn"
COLUMN, COLUMN_TYPE = "calculo", "JSON"

# Entornos de desarrollo que este script migra sin mas condiciones -> tabla `catalogos_campos` de ese entorno.
TARGETS = {"development": f"{PROJECT}.catalog_manager_dev.catalogos_campos"}

# Produccion: constante fija, nunca derivada de argumentos ni de variables de entorno. Solo se usa con --allow-production.
PRODUCTION_TARGET = f"{PROJECT}.catalog_manager.catalogos_campos"
PRODUCTION_PARTS = (PROJECT, "catalog_manager", "catalogos_campos")
# El UNICO DDL permitido en produccion, escrito aparte de plan(): si plan() cambiara, la guarda de main() lo detiene.
PRODUCTION_STATEMENT = "ALTER TABLE `" + PRODUCTION_TARGET + "` ADD COLUMN IF NOT EXISTS calculo JSON"


def resolve_target(environment, allow_production: bool = False) -> str:
    """Tabla a migrar para el entorno pedido; cualquier otro caso (sin entorno, produccion sin --allow-production, desconocido) se niega sin tocar nada."""

    if environment is None:
        sys.exit("Indica el entorno con --environment development|production. No se hace nada.")

    if environment == "production":
        if not allow_production:
            sys.exit("Produccion exige --allow-production explicito (ni siquiera el dry-run se hace sin el). No se hace nada.")

        if tuple(PRODUCTION_TARGET.split(".")) != PRODUCTION_PARTS:
            sys.exit("El destino de produccion no coincide con base-maestra-gn.catalog_manager.catalogos_campos. No se hace nada.")

        return PRODUCTION_TARGET

    if environment not in TARGETS:
        sys.exit(f"Entorno '{environment}' no valido: development o production. No se hace nada.")

    return TARGETS[environment]


def token(run=subprocess.run, which=shutil.which) -> str:
    gcloud = which("gcloud") or which("gcloud.cmd")
    active = run([gcloud, "config", "get-value", "account"], capture_output=True, text=True).stdout.strip()

    if active != ACCOUNT:
        sys.exit(f"La cuenta activa de gcloud es '{active}', se requiere {ACCOUNT}. No se hace nada.")

    result = run([gcloud, "auth", "print-access-token", f"--account={ACCOUNT}"], capture_output=True, text=True)

    if result.returncode != 0 or not result.stdout.strip():
        sys.exit(f"{ACCOUNT} no tiene una sesion valida. No se hace nada.")

    return result.stdout.strip()


def plan(table: str, existing: dict) -> list[str]:
    if COLUMN in existing:
        if existing[COLUMN] != COLUMN_TYPE:
            sys.exit(f"{COLUMN} ya existe con el tipo {existing[COLUMN]}. Se detiene.")

        return []

    return [f"ALTER TABLE `{table}` ADD COLUMN IF NOT EXISTS {COLUMN} {COLUMN_TYPE}"]


def main() -> None:
    apply = "--apply" in sys.argv
    environment = environment_from_argv(sys.argv)
    table = resolve_target(environment, "--allow-production" in sys.argv)
    project, dataset, name = table.split(".")

    # Solo datos no secretos: nunca credenciales.
    print(f"Entorno: {environment} -> project={project} dataset={dataset} table={name} column={COLUMN} type={COLUMN_TYPE} mode=NULLABLE")

    from google.cloud import bigquery
    from google.oauth2.credentials import Credentials

    client = bigquery.Client(project=PROJECT, credentials=Credentials(token()))
    existing = {f.name: f.field_type for f in client.get_table(table).schema}
    statements = plan(table, existing)

    print(f"current: {'PRESENT ' + existing[COLUMN] if COLUMN in existing else 'ABSENT'}")

    if environment == "production" and statements not in ([], [PRODUCTION_STATEMENT]):
        sys.exit("El plan de produccion no es exactamente el ALTER aditivo esperado. Se detiene sin ejecutar nada.")

    if not statements:
        print("Nada que hacer: la columna ya existe.")
        return

    print("planned action: ADD JSON NULLABLE")

    for statement in statements:
        print(f"  {statement}")

    if not apply:
        print(f"Dry-run: no se ejecuto nada. Usa --apply --environment {environment}" + (" --allow-production." if environment == "production" else "."))
        return

    for statement in statements:
        client.query(statement).result()

    print("Hecho.")


if __name__ == "__main__":
    main()
