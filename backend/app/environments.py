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
# Production no lleva lista de proyectos ni de datasets (decision del Owner, 30-12-2026): cada organizacion guarda sus tablas en el proyecto y dataset que tenga registrados, y el limite real son los
# permisos IAM de la cuenta del servicio. Solo quedan fuera los datasets internos (FORBIDDEN_CATALOG_DATASETS) y los de DEV.
# CAT-OBJETIVOS (28-12-2026): cada organizacion publica en `raw_objetivos` de su proyecto. `int_objetivos` queda solo para leer el plan de prueba publicado antes.
PROD_PLAN_DATASET = "raw_objetivos"
PROD_PLAN_LEGACY_LEDGER = ("base-maestra-gn", "int_objetivos")

# DEV comparte hoy el proyecto de GCP (no existe uno dedicado: separacion parcial, ver docs/entornos-dev-prod.md)
# pero usa datasets propios, con datos sinteticos.
DEV_GCP_PROJECT = "base-maestra-gn"
DEV_CONTROL_DATASET = "catalog_manager_dev"
DEV_CATALOG_DESTINATIONS = frozenset({("base-maestra-gn", "raw_catalogos_dev")})
DEV_PLAN_DESTINATIONS = frozenset({("base-maestra-gn", "int_objetivos_dev")})

# Proyecto de Firebase Auth. PROD usa el suyo; DEV admite hoy ese mismo (solo identidades simuladas o la cuenta propia) y, para probar la autenticacion real,
# un proyecto EXCLUSIVO de QA sin personas productivas, con nombre `catalog-manager-qa[-sufijo]`. Production nunca admite uno de QA.
FIREBASE_PROJECTS = {
    "production": frozenset({"base-maestra-gn"}),
    "development": frozenset({"base-maestra-gn"}),
}
QA_FIREBASE_PROJECT = re.compile(r"catalog-manager-qa(-[a-z0-9]{1,10})?")


def is_qa_firebase_project(project: str) -> bool:
    return QA_FIREBASE_PROJECT.fullmatch(project or "") is not None


# Firebase Local Emulator Suite: proyecto de demostracion (los `demo-*` no existen en la nube) y servidor solo en este equipo. Sus tokens NO van firmados, por eso
# todo esto es exclusivo de development: cualquier otra combinacion impide arrancar.
DEMO_FIREBASE_PROJECT = "demo-catalog-manager-qa"
AUTH_EMULATOR_HOST = re.compile(r"(127\.0\.0\.1|localhost):\d{2,5}")
IDENTITY_TOOLKIT_URL = "https://identitytoolkit.googleapis.com/v1"


def auth_emulator_host(settings) -> str:
    return (getattr(settings, "firebase_auth_emulator_host", "") or "").strip()


def auth_emulator_active(settings) -> bool:
    """True solo con las tres condiciones juntas: development, proyecto de demostracion y emulador local."""

    return (_env(settings) is Environment.DEVELOPMENT and firebase_project(settings) == DEMO_FIREBASE_PROJECT
            and AUTH_EMULATOR_HOST.fullmatch(auth_emulator_host(settings)) is not None)


def identity_toolkit_url(settings) -> str:
    """Base de las llamadas de Identity Toolkit: el servicio de Google o, con el emulador activo, solo el emulador (nunca ambos)."""

    if auth_emulator_active(settings):
        return f"http://{auth_emulator_host(settings)}/identitytoolkit.googleapis.com/v1"

    return IDENTITY_TOOLKIT_URL


def identity_admin_headers(settings) -> dict:
    """Cabeceras para las APIs administrativas de Identity Toolkit. Solo en development contra el proyecto de QA: la credencial del desarrollador (ADC de usuario)
    necesita indicar el proyecto de cuota. En cualquier otro caso, ninguna (production no cambia)."""

    project = firebase_project(settings)

    if _env(settings) is Environment.DEVELOPMENT and is_qa_firebase_project(project):
        return {"x-goog-user-project": project}

    return {}

LOCAL_FTP_HOST = re.compile(r"(localhost|127\.0\.0\.1|\[?::1\]?|.+\.(invalid|test|localhost))", re.IGNORECASE)
LOCAL_ORIGIN = re.compile(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(:\d+)?(/.*)?$", re.IGNORECASE)


@dataclass(frozen=True)
class Profile:
    gcp_projects: frozenset
    control_datasets: frozenset
    catalog_destinations: frozenset
    plan_destinations: frozenset = frozenset()     # CAT-OBJETIVOS: lista EXCLUSIVA de planes; nunca habilita un catalogo normal
    open_destinations: bool = False                # production: cualquier proyecto/dataset que no sea interno ni de DEV


# Bitacora que el consumidor de catalogos cuenta ademas de los eventos de publicacion (planes anteriores a anotar el catalogo en el evento; en DEV, su unica bitacora).
PLAN_COUNTED_LEDGERS = {Environment.PRODUCTION: PROD_PLAN_LEGACY_LEDGER, Environment.DEVELOPMENT: ("base-maestra-gn", "int_objetivos_dev")}

PROFILES = {
    Environment.PRODUCTION: Profile(
        frozenset({PROD_GCP_PROJECT}), frozenset({PROD_CONTROL_DATASET}), frozenset(), frozenset({PROD_PLAN_LEGACY_LEDGER}), open_destinations=True,
    ),
    Environment.DEVELOPMENT: Profile(
        frozenset({DEV_GCP_PROJECT}), frozenset({DEV_CONTROL_DATASET}), DEV_CATALOG_DESTINATIONS, DEV_PLAN_DESTINATIONS,
    ),
}


def _env(settings) -> Environment:
    return Environment.parse(settings.environment)


# --- Barrera de DESTINO de catalogo (Paso F-A) --------------------------------------------------------
# Dos conceptos distintos que NO deben confundirse:
#   * acceso TECNICO interno: el proceso lee/escribe sus propios metadatos (`_allowed_pair`);
#   * DESTINO valido de un catalogo: en DEV solo `catalog_destinations`; en production cualquiera. Nunca un dataset prohibido.
# Ninguna regla usa prefijos/sufijos: raw_*, int_*, bi_* no autorizan nada. Lista real encontrada en el repo
# (metadatos DEV/PROD y respaldos de scripts/backup_catalog_manager.py); cualquier otro dataset interno
# nuevo debe agregarse AQUI de forma explicita.
FORBIDDEN_CATALOG_DATASETS = frozenset({"catalog_manager", "catalog_manager_dev", "catalog_manager_backups"})
# Con destinos abiertos, ademas: lo que es de DEV (production nunca lo toca) y, como destino de CATALOGO, los datasets de planes.
DEV_ONLY_DATASETS = frozenset(dataset for _, dataset in DEV_CATALOG_DESTINATIONS | DEV_PLAN_DESTINATIONS)
PLAN_DATASETS = frozenset({PROD_PLAN_DATASET, PROD_PLAN_LEGACY_LEDGER[1]})


def _open_data_dataset(dataset: str) -> bool:
    return str(dataset).strip().lower() not in FORBIDDEN_CATALOG_DATASETS | DEV_ONLY_DATASETS


def catalog_barrier(env: Environment):
    """Barrera explicita de destinos para un entorno (`test` no tiene destinos reales: barrera vacia)."""

    from app.services.catalog_dataset_policy import Barrier

    profile = PROFILES.get(env)

    if profile is None:
        return Barrier(forbidden=FORBIDDEN_CATALOG_DATASETS)

    technical = frozenset((project, dataset) for project in profile.gcp_projects for dataset in profile.control_datasets)

    forbidden = FORBIDDEN_CATALOG_DATASETS

    if profile.open_destinations:
        forbidden = forbidden | DEV_ONLY_DATASETS | PLAN_DATASETS

    return Barrier(profile.catalog_destinations, forbidden, technical, profile.open_destinations)


def is_catalog_destination(settings, project: str, dataset: str) -> bool:
    """True solo si (proyecto, dataset) es un DESTINO valido de catalogo en el entorno activo. El dataset de metadatos
    es accesible para el servicio, pero NO es destino."""

    return catalog_barrier(_env(settings)).admits(project, dataset)


def is_plan_destination(settings, project: str, dataset: str) -> bool:
    """True solo si (proyecto, dataset) es un destino de Plan de objetivos en el entorno activo."""

    env = _env(settings)

    if env is Environment.TEST:
        return False

    profile = PROFILES[env]

    return (project, dataset) in profile.plan_destinations or (profile.open_destinations and bool(project) and dataset == PROD_PLAN_DATASET)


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

    qa_allowed = env is Environment.DEVELOPMENT and is_qa_firebase_project(firebase_project(settings))

    if auth_emulator_host(settings) or firebase_project(settings).startswith("demo-"):
        qa_allowed = auth_emulator_active(settings)

        if env is not Environment.DEVELOPMENT:
            problems.append(f"el emulador de Firebase (FIREBASE_AUTH_EMULATOR_HOST / proyecto demo-*) no es valido en {env.value}")
        elif not qa_allowed:
            problems.append(f"el emulador de Firebase exige FIREBASE_PROJECT_ID={DEMO_FIREBASE_PROJECT} y FIREBASE_AUTH_EMULATOR_HOST local (127.0.0.1:puerto)")

    if firebase_project(settings) not in FIREBASE_PROJECTS[env.value] and not qa_allowed:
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
            or (profile.open_destinations and _open_data_dataset(dataset))
            or (project, dataset) in profile.catalog_destinations
            or (project, dataset) in profile.plan_destinations)


def check_table_ref(settings, ref: str) -> None:
    """`proyecto.dataset.tabla` (o con comillas) debe pertenecer al entorno activo."""

    if _env(settings) is Environment.TEST:
        return

    parts = ref.strip("`").split(".")

    if len(parts) < 2 or not _allowed_pair(settings, parts[0], parts[1]):
        raise EnvironmentViolation(
            f"Recurso fuera del entorno {_env(settings).value}: {'.'.join(parts[:2])}. Operacion bloqueada."
        )


def check_sql(settings, sql: str, source: str | None = None) -> None:
    """Todo `proyecto.dataset.x` con comillas invertidas que mencione la consulta debe ser del entorno.

    `source` (`proyecto.dataset.tabla`) es la tabla de dias que configuro un superadministrador: solo en production, para una lectura, y nunca del dataset de control."""

    if _env(settings) is Environment.TEST:
        return

    for project, dataset in {(m.group(1), m.group(2)) for m in _REF.finditer(sql)}:
        external = (source is not None and _env(settings) is Environment.PRODUCTION and source.split(".")[:2] == [project, dataset]
                    and dataset != settings.catalog_manager_dataset)

        if not external and not _allowed_pair(settings, project, dataset):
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
