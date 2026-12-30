"""Politica PURA de datasets destino de un catalogo (Paso F-A de "Dataset configurable por catalogo"). Solo biblioteca estandar: sin BigQuery, FastAPI, red ni credenciales.

Responde, sin consultar nada: ¿este proyecto/dataset esta permitido como DESTINO de un catalogo de ESTA organizacion en ESTE entorno?

Defensa en profundidad (decision D7/D11, en este orden):
  1. formato valido del dataset (reglas de identificador de BigQuery);
  2. el proyecto es SIEMPRE el de la organizacion (nunca lo envia el usuario);
  3. el dataset esta en la allowlist ACTIVA de la organizacion (metadata `organization_catalog_datasets`);
  4. la barrera EXPLICITA del entorno lo admite como destino: no esta prohibido y esta en la lista de destinos del entorno.
Solo despues, y fuera de este modulo (F-B), se comprueba que el dataset exista (`get_dataset`, falla cerrada). Nunca se consulta primero un dataset arbitrario del usuario.

Un NOMBRE de dataset no es un control de seguridad: ni `raw_*`, ni `int_*`, ni `bi_*` autorizan nada. La barrera es una lista explicita de pares (proyecto, dataset) por entorno, mas una lista
explicita de datasets que NUNCA son destino (metadatos, respaldos, infraestructura). El acceso tecnico interno (p. ej. el dataset de metadatos de Catalog Manager) NO es un destino valido.

El modulo devuelve resultados estructurados (sin excepciones ni codigos HTTP): quien lo cablee (F-B) los traduce a CATALOG_DATASET_INVALID / _NOT_ALLOWED / _NOT_FOUND.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# BigQuery: un dataset admite letras, numeros y guion bajo (sin guion). Un proyecto de GCP: 6-30 caracteres, minusculas, numeros y guiones, empieza con letra y no termina en guion.
DATASET_ID = re.compile(r"[A-Za-z0-9_]{1,1024}", re.ASCII)
PROJECT_ID = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", re.ASCII)

# Motivos estructurados (el cableado los traduce a codigos estables).
REASON_INVALID_FORMAT = "invalid_format"
REASON_NO_DEFAULT = "no_default"
REASON_NOT_IN_ORGANIZATION_ALLOWLIST = "not_in_organization_allowlist"
REASON_INACTIVE = "inactive"
REASON_FORBIDDEN_DATASET = "forbidden_dataset"
REASON_NOT_IN_ENVIRONMENT = "not_in_environment"

# Problemas de integridad de la allowlist y del backfill.
PROBLEM_EMPTY_VALUE = "empty_value"
PROBLEM_PROJECT_MISMATCH = "project_mismatch"
PROBLEM_DUPLICATE = "duplicate"
PROBLEM_MULTIPLE_DEFAULTS = "multiple_defaults"
PROBLEM_INACTIVE_DEFAULT = "inactive_default"
PROBLEM_NO_ACTIVE_ENTRY = "no_active_entry"
PROBLEM_INVALID_FORMAT = "invalid_format"
PROBLEM_FORBIDDEN_DATASET = "forbidden_dataset"
PROBLEM_NOT_IN_ENVIRONMENT = "not_in_environment"


@dataclass(frozen=True)
class Barrier:
    """Barrera maxima del entorno, explicita. `destinations`: pares (proyecto, dataset) admitidos como destino de catalogo. `forbidden`: datasets que NUNCA son destino (se comparan sin
    distinguir mayusculas, a proposito: un destino prohibido no se esquiva cambiando una letra). `technical`: pares de acceso interno (p. ej. metadatos), que no son destino."""

    destinations: frozenset = frozenset()
    forbidden: frozenset = frozenset()
    technical: frozenset = frozenset()
    any_destination: bool = False      # sin lista: se admite todo par no prohibido

    def is_forbidden(self, project: str, dataset: str) -> bool:
        return str(dataset).strip().lower() in {name.lower() for name in self.forbidden} or (project, dataset) in self.technical

    def admits(self, project: str, dataset: str) -> bool:
        return (self.any_destination or (project, dataset) in self.destinations) and not self.is_forbidden(project, dataset)


@dataclass(frozen=True)
class AllowlistEntry:
    """Una fila de `organization_catalog_datasets`. La clave logica es (organizacion_id, proyecto_bigquery, dataset_bigquery)."""

    organizacion_id: str
    proyecto_bigquery: str
    dataset_bigquery: str
    es_default: bool = False
    activo: bool = True

    @property
    def key(self) -> tuple:
        return (self.organizacion_id, self.proyecto_bigquery, self.dataset_bigquery)


@dataclass(frozen=True)
class DatasetDecision:
    """Resultado de evaluar un destino. `project` y `dataset` son los valores RESUELTOS (el default si no se pidio ninguno); solo son fiables si `allowed`."""

    allowed: bool
    project: str | None = None
    dataset: str | None = None
    reason: str | None = None
    is_default: bool = False


@dataclass(frozen=True)
class Problem:
    code: str
    detail: str = ""
    key: tuple = ()


# --- formato ----------------------------------------------------------------------------------------------------------------------------

def dataset_format_problem(value) -> str | None:
    """None si `value` es un identificador de dataset valido de BigQuery; si no, el motivo. No recorta ni corrige: un valor con espacios es invalido."""

    if not isinstance(value, str) or value == "":
        return "El dataset no puede estar vacio."

    if not DATASET_ID.fullmatch(value):
        return "El dataset solo admite letras, numeros y guion bajo (hasta 1024 caracteres)."

    return None


def project_format_problem(value) -> str | None:
    if not isinstance(value, str) or value == "":
        return "El proyecto no puede estar vacio."

    if not PROJECT_ID.fullmatch(value):
        return "El proyecto no es un identificador de proyecto de GCP valido."

    return None


# --- decision de destino -----------------------------------------------------------------------------------------------------------

def _entries_of(organization_id: str, entries: Iterable[AllowlistEntry]) -> list[AllowlistEntry]:
    return [entry for entry in entries if entry.organizacion_id == organization_id]


def evaluate_catalog_dataset(
    organization_id: str,
    organization_project: str,
    entries: Iterable[AllowlistEntry],
    requested_dataset: str | None,
    barrier: Barrier,
) -> DatasetDecision:
    """Decide el destino de un catalogo NUEVO de la organizacion. `requested_dataset=None` = el cliente no eligio: se usa el default de la organizacion (compatibilidad). El proyecto es el de la
    organizacion; el usuario nunca lo envia. No consulta BigQuery."""

    own = _entries_of(organization_id, entries)

    if project_format_problem(organization_project) is not None:
        return DatasetDecision(False, reason=REASON_INVALID_FORMAT)

    if requested_dataset is None:
        defaults = [entry for entry in own if entry.es_default and entry.activo and entry.proyecto_bigquery == organization_project]

        if len(defaults) != 1:
            return DatasetDecision(False, reason=REASON_NO_DEFAULT)

        dataset, is_default = defaults[0].dataset_bigquery, True
    else:
        if dataset_format_problem(requested_dataset) is not None:
            return DatasetDecision(False, reason=REASON_INVALID_FORMAT)

        dataset, is_default = requested_dataset, False

    match = next((entry for entry in own if entry.proyecto_bigquery == organization_project and entry.dataset_bigquery == dataset), None)

    if match is None:
        return DatasetDecision(False, reason=REASON_NOT_IN_ORGANIZATION_ALLOWLIST)

    if not match.activo:
        return DatasetDecision(False, reason=REASON_INACTIVE)

    if barrier.is_forbidden(organization_project, dataset):
        return DatasetDecision(False, reason=REASON_FORBIDDEN_DATASET)

    if not barrier.admits(organization_project, dataset):
        return DatasetDecision(False, reason=REASON_NOT_IN_ENVIRONMENT)

    return DatasetDecision(True, project=organization_project, dataset=dataset, is_default=is_default or match.es_default)


def evaluate_organization_config(project, dataset, barrier: Barrier) -> DatasetDecision:
    """Validacion ESTRICTA para ESCRIBIR `proyecto_bigquery` / `dataset_catalogos` de una organizacion (strict on write): formato, no prohibido/tecnico y admitido por el entorno. La LECTURA de
    una organizacion historica no pasa por aqui (compatible on read). Helper listo para F-B; no esta cableado a ninguna ruta."""

    if project_format_problem(project) is not None or dataset_format_problem(dataset) is not None:
        return DatasetDecision(False, reason=REASON_INVALID_FORMAT)

    if barrier.is_forbidden(project, dataset):
        return DatasetDecision(False, reason=REASON_FORBIDDEN_DATASET)

    if not barrier.admits(project, dataset):
        return DatasetDecision(False, reason=REASON_NOT_IN_ENVIRONMENT)

    return DatasetDecision(True, project=project, dataset=dataset)


# --- integridad de la allowlist -------------------------------------------------------------------------------------------------------

def allowlist_problems(organizations: Mapping[str, str], entries: Iterable[AllowlistEntry], barrier: Barrier | None = None) -> list[Problem]:
    """Invariantes de la allowlist (BigQuery no tiene restricciones fisicas: se hacen cumplir aqui, en la migracion y en las pruebas). `organizations`: {organizacion_id: proyecto_bigquery}.

      * valores no vacios y con formato valido; * el proyecto de cada fila es el de su organizacion; * sin duplicados organizacion/proyecto/dataset;
      * como maximo UN default por organizacion y debe estar activo; * toda organizacion tiene al menos una fila activa; * (con `barrier`) ningun dataset prohibido ni fuera del entorno.
    """

    entries = list(entries)
    problems: list[Problem] = []
    seen: set = set()

    for entry in entries:
        if not entry.organizacion_id or not entry.proyecto_bigquery or not entry.dataset_bigquery:
            problems.append(Problem(PROBLEM_EMPTY_VALUE, "organizacion, proyecto y dataset son obligatorios", entry.key))
            continue

        if project_format_problem(entry.proyecto_bigquery) or dataset_format_problem(entry.dataset_bigquery):
            problems.append(Problem(PROBLEM_INVALID_FORMAT, "proyecto o dataset con formato invalido", entry.key))

        expected = organizations.get(entry.organizacion_id)

        if expected is not None and entry.proyecto_bigquery != expected:
            problems.append(Problem(PROBLEM_PROJECT_MISMATCH, "el proyecto no es el de la organizacion", entry.key))

        if entry.key in seen:
            problems.append(Problem(PROBLEM_DUPLICATE, "fila duplicada", entry.key))

        seen.add(entry.key)

        if barrier is not None and entry.activo:
            if barrier.is_forbidden(entry.proyecto_bigquery, entry.dataset_bigquery):
                problems.append(Problem(PROBLEM_FORBIDDEN_DATASET, "dataset prohibido como destino", entry.key))
            elif not barrier.admits(entry.proyecto_bigquery, entry.dataset_bigquery):
                problems.append(Problem(PROBLEM_NOT_IN_ENVIRONMENT, "dataset fuera de la barrera del entorno", entry.key))

    for organization_id in organizations:
        own = _entries_of(organization_id, entries)
        defaults = [entry for entry in own if entry.es_default]

        if len(defaults) > 1:
            problems.append(Problem(PROBLEM_MULTIPLE_DEFAULTS, "mas de un default", (organization_id,)))

        if any(not entry.activo for entry in defaults):
            problems.append(Problem(PROBLEM_INACTIVE_DEFAULT, "el default debe estar activo", (organization_id,)))

        if not any(entry.activo for entry in own):
            problems.append(Problem(PROBLEM_NO_ACTIVE_ENTRY, "la organizacion no tiene ningun dataset activo", (organization_id,)))

    return problems


# --- backfill ---------------------------------------------------------------------------------------------------------------------------

@dataclass
class BackfillPlan:
    """Lo que el backfill haria. `inserts`: entradas nuevas; `already`: ya existian; `anomalies`: organizaciones NO migradas por una configuracion peligrosa o inconsistente (no se corrigen)."""

    inserts: list = field(default_factory=list)
    already: list = field(default_factory=list)
    anomalies: list = field(default_factory=list)


def plan_backfill(organizations: Iterable[Mapping], existing: Iterable[AllowlistEntry], barrier: Barrier) -> BackfillPlan:
    """Cada organizacion conserva como opcion activa su configuracion actual (`proyecto_bigquery`, `dataset_catalogos`). Idempotente: lo que ya existe no se vuelve a insertar. Un valor vacio, con
    formato invalido, prohibido o fuera del entorno es una ANOMALIA: se reporta y no se inserta nada (nunca se corrige en silencio). Solo es default si la organizacion aun no tiene uno."""

    existing = list(existing)
    plan = BackfillPlan()
    taken: set = {entry.key for entry in existing}

    for organization in organizations:
        organization_id = str(organization.get("organizacion_id") or "")
        project = organization.get("proyecto_bigquery")
        dataset = organization.get("dataset_catalogos")
        key = (organization_id, project, dataset)

        if not organization_id:
            plan.anomalies.append(Problem(PROBLEM_EMPTY_VALUE, "organizacion sin identificador", key))
            continue

        if not project or not dataset:
            plan.anomalies.append(Problem(PROBLEM_EMPTY_VALUE, "proyecto o dataset vacio", key))
            continue

        decision = evaluate_organization_config(project, dataset, barrier)

        if not decision.allowed:
            code = {
                REASON_INVALID_FORMAT: PROBLEM_INVALID_FORMAT,
                REASON_FORBIDDEN_DATASET: PROBLEM_FORBIDDEN_DATASET,
                REASON_NOT_IN_ENVIRONMENT: PROBLEM_NOT_IN_ENVIRONMENT,
            }[decision.reason]
            plan.anomalies.append(Problem(code, f"configuracion de la organizacion rechazada ({decision.reason})", key))
            continue

        if key in taken:
            plan.already.append(AllowlistEntry(organization_id, project, dataset, es_default=any(e.key == key and e.es_default for e in existing), activo=True))
            continue

        has_default = any(entry.organizacion_id == organization_id and entry.es_default and entry.activo for entry in existing)
        entry = AllowlistEntry(organization_id, project, dataset, es_default=not has_default, activo=True)
        plan.inserts.append(entry)
        taken.add(key)
        existing.append(entry)

    return plan
