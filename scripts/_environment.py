"""A-21: los scripts administrativos de GCP operan sobre PRODUCCION; escribir exige decirlo explicitamente.

Ser `bdccenter` (identidad) no decide DONDE se escribe: el entorno se elige con `--environment production`.
Sin ese argumento solo se permite el dry-run; con `--environment development` el script se niega (estas
herramientas no tienen modo DEV: no deben apuntar a PROD por omision ni por un `.env` local).
"""

import sys

TARGET = "base-maestra-gn.catalog_manager (production)"
DEV_DATASET = "catalog_manager_dev"


def control_dataset(environment, apply, what="este script"):
    """Dataset de control para las migraciones que tambien tienen modo DEV: `development` -> `catalog_manager_dev`; lo demas, las reglas de siempre."""

    if environment == "development":
        print(f"Entorno: development -> base-maestra-gn.{DEV_DATASET}")

        return DEV_DATASET

    require_environment(environment, apply, what)

    return "catalog_manager"


def environment_from_argv(argv):
    for index, item in enumerate(argv):
        if item == "--environment" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith("--environment="):
            return item.split("=", 1)[1]

    return None


def require_environment(environment, apply, what="este script"):
    """Aborta si se pide otro entorno o si se intenta escribir sin `--environment production`."""

    if environment not in (None, "production"):
        sys.exit(f"{what} solo opera sobre production ({TARGET}); no tiene modo '{environment}'. No se hace nada.")

    if apply and environment != "production":
        sys.exit(f"Escribir en {TARGET} exige --environment production. No se hace nada.")

    print(f"Entorno: {'production' if environment == 'production' else 'sin definir (solo dry-run)'} -> {TARGET}")
