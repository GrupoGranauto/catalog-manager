"""A-21: separacion DEV / PROD.

Un entorno explicito (`Environment`) decide QUE recursos puede usar el proceso. La pertenencia de un recurso a
un entorno sale de las listas permitidas de este modulo (allowlist), nunca de adivinar por el nombre
("_dev", "prod"...). Tres capas, todas que fallan cerrado:

1. `validate_settings`: al arrancar, combinaciones peligrosas (DEV con el dataset de control de PROD, PROD con
   un dataset DEV, DEV con el FTP real, PROD con origenes `localhost`...) impiden iniciar.
2. `check_sql` / `check_table_ref`: antes de cada consulta a BigQuery se comprueba que los proyectos y
   datasets que menciona pertenezcan al entorno activo. Los destinos de los catalogos salen de la tabla
   `organizaciones` (datos), asi que esta es la barrera que impide que un `catalog_id` DEV apunte a una tabla PROD.
3. En `test`, `install_test_guards` hace que cualquier cliente REAL de BigQuery o FTP falle antes de tocar la red.

Si no se define ENVIRONMENT el entorno es `development` (nunca production) y, como DEV no admite los recursos
de PROD, el servicio no arranca contra produccion por omision.
"""

import ftplib
import logging
import re
import sys
from dataclasses import dataclass
from enum import Enum
from types import SimpleNamespace

logger = logging.getLogger(__name__)


class Environment(str, Enum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"

    @classmethod
    def parse(cls, value) -> "Environment":
        if isinstance(value, cls):
            return value

        try:
            return cls(str(value).strip().lower())
        except ValueError:
            raise ConfigurationError(
                f"ENVIRONMENT no es valido: use uno de {', '.join(e.value for e in cls)}"
            ) from None


class ConfigurationError(ValueError):
    """Configuracion incoherente o peligrosa: el servicio no debe arrancar."""


class EnvironmentViolation(RuntimeError):
    """Una operacion intento usar un recurso de otro entorno; se bloquea ANTES de cualquier I/O."""


# --- Recursos por entorno (allowlist explicita) ------------------------------------------------------

PROD_GCP_PROJECT = "base-maestra-gn"
PROD_CONTROL_DATASET = "catalog_manager"
# Destinos (proyecto, dataset) de las tablas de catalogo de las organizaciones productivas actuales.
PROD_CATALOG_DESTINATIONS = frozenset(
    (project, "raw_catalogos")
    for project in (
        "base-maestra-delbravo", "base-maestra-gn", "base-maestra-huerpel", "base-maestra-mena",
        "base-maestra-sado", "base-maestra-sierra", "gasme-bi",
    )
)

# DEV comparte hoy el proyecto de GCP (no existe uno dedicado: separacion parcial, ver docs/entornos-dev-prod.md)
# pero usa datasets propios, con datos sinteticos.
DEV_GCP_PROJECT = "base-maestra-gn"
DEV_CONTROL_DATASET = "catalog_manager_dev"
DEV_CATALOG_DESTINATIONS = frozenset({("base-maestra-gn", "raw_catalogos_dev")})

# Proyecto de Firebase Auth. Hoy PROD y DEV comparten el unico que existe (pendiente: Firebase DEV).
FIREBASE_PROJECTS = {
    "production": frozenset({"base-maestra-gn"}),
    "development": frozenset({"base-maestra-gn"}),
}

LOCAL_FTP_HOST = re.compile(r"(localhost|127\.0\.0\.1|\[?::1\]?|.+\.(invalid|test|localhost))", re.IGNORECASE)
LOCAL_ORIGIN = re.compile(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(:\d+)?(/.*)?$", re.IGNORECASE)


@dataclass(frozen=True)
class Profile:
    gcp_projects: frozenset
    control_datasets: frozenset
    catalog_destinations: frozenset


PROFILES = {
    Environment.PRODUCTION: Profile(
        frozenset({PROD_GCP_PROJECT}), frozenset({PROD_CONTROL_DATASET}), PROD_CATALOG_DESTINATIONS,
    ),
    Environment.DEVELOPMENT: Profile(
        frozenset({DEV_GCP_PROJECT}), frozenset({DEV_CONTROL_DATASET}), DEV_CATALOG_DESTINATIONS,
    ),
}


def _env(settings) -> Environment:
    return Environment.parse(settings.environment)


# --- Barrera de DESTINO de catalogo (Paso F-A) --------------------------------------------------------
# Dos conceptos distintos que NO deben confundirse:
#   * acceso TECNICO interno: el proceso lee/escribe sus propios metadatos (`_allowed_pair`);
#   * DESTINO valido de un catalogo: solo `catalog_destinations` y nunca un dataset prohibido.
# Ninguna regla usa prefijos/sufijos: raw_*, int_*, bi_* no autorizan nada. Lista real encontrada en el repo
# (metadatos DEV/PROD y respaldos de scripts/backup_catalog_manager.py); cualquier otro dataset interno
# nuevo debe agregarse AQUI de forma explicita.
FORBIDDEN_CATALOG_DATASETS = frozenset({"catalog_manager", "catalog_manager_dev", "catalog_manager_backups"})


def catalog_barrier(env: Environment):
    """Barrera explicita de destinos para un entorno (`test` no tiene destinos reales: barrera vacia)."""

    from app.services.catalog_dataset_policy import Barrier

    profile = PROFILES.get(env)

    if profile is None:
        return Barrier(forbidden=FORBIDDEN_CATALOG_DATASETS)

    technical = frozenset((project, dataset) for project in profile.gcp_projects for dataset in profile.control_datasets)

    return Barrier(profile.catalog_destinations, FORBIDDEN_CATALOG_DATASETS, technical)


def is_catalog_destination(settings, project: str, dataset: str) -> bool:
    """True solo si (proyecto, dataset) es un DESTINO valido de catalogo en el entorno activo. El dataset de metadatos
    es accesible para el servicio, pero NO es destino."""

    return catalog_barrier(_env(settings)).admits(project, dataset)


def check_dataset_ref(settings, project: str, dataset: str) -> None:
    """Guardia para `get_dataset` / validaciones futuras: solo se consulta un dataset del entorno activo (metadatos
    o destino). Falla cerrada ANTES de cualquier I/O; no decide si es destino valido (eso es `is_catalog_destination`)."""

    if _env(settings) is Environment.TEST:
        return

    if not _allowed_pair(settings, project, dataset):
        raise EnvironmentViolation(
            f"Dataset fuera del entorno {_env(settings).value}: {project}.{dataset}. Consulta bloqueada."
        )


def firebase_project(settings) -> str:
    return (getattr(settings, "firebase_project_id", "") or settings.google_cloud_project).strip()


# --- 1) Validacion de arranque -------------------------------------------------------------------------

def validate_settings(settings) -> None:
    """Falla (ConfigurationError) si la configuracion mezcla recursos de otro entorno."""

    env = _env(settings)

    if env is Environment.TEST:
        return                                 # sin recursos reales: lo garantizan los guards de I/O

    profile = PROFILES[env]
    problems = []

    if settings.google_cloud_project not in profile.gcp_projects:
        problems.append(f"GOOGLE_CLOUD_PROJECT '{settings.google_cloud_project}' no pertenece a {env.value}")

    if settings.catalog_manager_dataset not in profile.control_datasets:
        problems.append(
            f"CATALOG_MANAGER_DATASET '{settings.catalog_manager_dataset}' no pertenece a {env.value} "
            f"(esperado: {', '.join(sorted(profile.control_datasets))})"
        )

    if firebase_project(settings) not in FIREBASE_PROJECTS[env.value]:
        problems.append(f"FIREBASE_PROJECT_ID '{firebase_project(settings)}' no pertenece a {env.value}")

    local_ftp = bool(LOCAL_FTP_HOST.fullmatch(settings.ftp_host.strip()))

    if env is Environment.DEVELOPMENT and not local_ftp:
        problems.append("FTP_HOST apunta a un servidor real: development solo admite un FTP local/falso "
                        "(localhost, 127.0.0.1, *.invalid, *.test)")
    if env is Environment.PRODUCTION and local_ftp:
        problems.append("FTP_HOST es un FTP local/falso: no es valido en production")

    if env is Environment.PRODUCTION and settings.ftp_security.strip().lower() != "tls":
        problems.append("FTP_SECURITY debe ser 'tls' en production: el FTP sin cifrar no esta permitido (A-35)")

    if env is Environment.PRODUCTION:
        for origin in settings.cors_origins_list:
            if LOCAL_ORIGIN.match(origin):
                problems.append(f"CORS_ORIGINS contiene un origen local ({origin}): no es valido en production")
            elif not origin.lower().startswith("https://"):
                problems.append(f"CORS_ORIGINS debe usar https en production ({origin})")

        if not settings.cors_origins_list:
            problems.append("CORS_ORIGINS no puede estar vacio en production")

    if problems:
        raise ConfigurationError("Configuracion de entorno no valida (" + env.value + "): " + "; ".join(problems))


# --- 2) Guardia de BigQuery (antes de cada consulta) ----------------------------------------------------

_REF = re.compile(r"`([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.[^`]*`")


def _allowed_pair(settings, project: str, dataset: str) -> bool:
    env = _env(settings)
    profile = PROFILES[env]

    return ((project, dataset) == (settings.google_cloud_project, settings.catalog_manager_dataset)
            or (project, dataset) in profile.catalog_destinations)


def check_table_ref(settings, ref: str) -> None:
    """`proyecto.dataset.tabla` (o con comillas) debe pertenecer al entorno activo."""

    if _env(settings) is Environment.TEST:
        return

    parts = ref.strip("`").split(".")

    if len(parts) < 2 or not _allowed_pair(settings, parts[0], parts[1]):
        raise EnvironmentViolation(
            f"Recurso fuera del entorno {_env(settings).value}: {'.'.join(parts[:2])}. Operacion bloqueada."
        )


def check_sql(settings, sql: str) -> None:
    """Todo `proyecto.dataset.x` con comillas invertidas que mencione la consulta debe ser del entorno."""

    if _env(settings) is Environment.TEST:
        return

    for project, dataset in {(m.group(1), m.group(2)) for m in _REF.finditer(sql)}:
        if not _allowed_pair(settings, project, dataset):
            raise EnvironmentViolation(
                f"Recurso fuera del entorno {_env(settings).value}: {project}.{dataset}. Consulta bloqueada."
            )


# --- 3) Guardias de la suite de pruebas -----------------------------------------------------------------

def running_under_test_runner() -> bool:
    """True si el proceso es unittest/pytest: en ese caso el entorno es `test` y no se lee `.env`."""

    argv0 = (sys.argv[0] if sys.argv else "").replace("\\", "/").lower()

    # `python -m unittest` reescribe argv[0] como "<python> -m unittest".
    return any(marker in argv0 for marker in ("/unittest/", "/pytest/", "/_pytest/", "-m unittest", "-m pytest")) \
        or argv0.rsplit("/", 1)[-1].startswith("test_")


class RealResourceInTest(AssertionError):
    pass


def _blocked(kind):
    def blocked(*args, **kwargs):
        raise RealResourceInTest(f"La suite de pruebas intento usar un recurso REAL ({kind}). Use un doble.")

    return blocked


_guards_installed = False


def install_test_guards() -> None:
    """En `test`, los clientes reales de BigQuery y FTP fallan al usarse (los dobles, que reemplazan la clase,
    no se ven afectados)."""

    global _guards_installed

    if _guards_installed:
        return

    # La clase REAL, aunque una prueba haya reemplazado `google.cloud.bigquery.Client` por un doble al importar.
    from google.cloud.bigquery import client as bigquery_client

    bigquery = SimpleNamespace(Client=bigquery_client.Client)

    for name in ("query", "get_table", "get_dataset", "list_datasets", "get_job", "insert_rows_json", "create_table", "delete_table", "load_table_from_file"):
        if hasattr(bigquery.Client, name):
            setattr(bigquery.Client, name, _blocked(f"BigQuery.{name}"))

    ftplib.FTP.connect = _blocked("FTP.connect")
    _guards_installed = True


# --- Arranque -------------------------------------------------------------------------------------------

def describe(settings) -> str:
    return (f"environment={_env(settings).value} gcp_project={settings.google_cloud_project} "
            f"control_dataset={settings.catalog_manager_dataset} firebase_project={firebase_project(settings)}")
