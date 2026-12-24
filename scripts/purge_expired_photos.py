"""Atajo local de `python -m app.maintenance.purge_photos` (la imagen de la API solo incluye `app/`: en el servidor se usa el modulo).

    python scripts/purge_expired_photos.py            # dry-run: solo cuenta
    python scripts/purge_expired_photos.py --apply --environment production    # borra del FTPS y limpia la referencia
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from _environment import environment_from_argv, require_environment  # noqa: E402
from app.maintenance.purge_photos import main, run  # noqa: E402,F401

def bind_production() -> None:
    """Antes de borrar: la configuracion cargada debe ser la de produccion y BigQuery usa la cuenta comprobada (no las credenciales locales)."""

    from google.oauth2.credentials import Credentials
    from migrate_image_cleanup_table import token  # comprueba la cuenta bdccenter

    from app.config import settings
    from app.services import gcp_credentials

    target = (settings.google_cloud_project, settings.catalog_manager_dataset)

    if not settings.is_production or target != ("base-maestra-gn", "catalog_manager"):
        sys.exit("La configuracion cargada no es la de production. No se hace nada.")

    credentials = Credentials(token())
    gcp_credentials.load_credentials = lambda scopes: credentials


def cli(argv, runner=run, bind=bind_production) -> None:
    """OPS-01 (A-21): borrar exige `--environment production`, esa configuracion y la cuenta comprobada; sin `--apply` solo cuenta."""

    apply = "--apply" in argv
    require_environment(environment_from_argv(argv), apply, "purge_expired_photos.py")

    if apply:
        bind()

    runner()


if __name__ == "__main__":
    cli(sys.argv)
