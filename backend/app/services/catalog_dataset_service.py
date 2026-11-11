"""Seleccion y validacion del dataset destino de un catalogo (Paso F-B de "Dataset configurable por catalogo"; ver docs/catalog-datasets.md).

UNICO punto de entrada para `POST /catalogs`, `POST /catalogs/import-file` y el endpoint de opciones: las rutas no repiten reglas. Las reglas puras viven en `catalog_dataset_policy`; aqui solo se
reunen los datos (allowlist de la organizacion, barrera del entorno) y se verifica la existencia real.

Secuencia (D11, nunca se omite un paso ni se consulta primero un dataset arbitrario):
    organizacion autorizada (la ruta) -> dataset pedido / default -> allowlist organizacional -> barrera de entorno -> existencia real (`get_dataset`, falla cerrada) -> persistir (create_catalog).

Transicion (compatibilidad): una organizacion SIN ninguna fila en la allowlist (tabla aun no migrada, u organizacion creada despues de la migracion) usa su propia configuracion
(`proyecto_bigquery`, `dataset_catalogos`) como unica opcion, y esa configuracion tambien pasa por la barrera. En cuanto la organizacion tiene filas, la allowlist es la UNICA autoridad:
una allowlist con todo inactivo o rota NO se esconde con el fallback.
"""

import logging

from fastapi import HTTPException
from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery

from app.config import settings
from app.environments import Environment, catalog_barrier
from app.services import catalog_dataset_policy as policy
from app.services.bigquery_service import bigquery_service

logger = logging.getLogger(__name__)

ALLOWLIST_TABLE = "organization_catalog_datasets"

CATALOG_DATASET_INVALID = "CATALOG_DATASET_INVALID"
CATALOG_DATASET_NOT_ALLOWED = "CATALOG_DATASET_NOT_ALLOWED"
CATALOG_DATASET_NOT_FOUND = "CATALOG_DATASET_NOT_FOUND"
CATALOG_DATASET_IMMUTABLE = "CATALOG_DATASET_IMMUTABLE"
CATALOG_DATASET_NOT_AVAILABLE = "CATALOG_DATASET_NOT_AVAILABLE"

MESSAGES = {
    CATALOG_DATASET_INVALID: "El dataset indicado no es válido.",
    CATALOG_DATASET_NOT_ALLOWED: "El dataset indicado no está permitido para esta organización.",
    CATALOG_DATASET_NOT_FOUND: "El dataset indicado no existe o no se pudo verificar.",
    CATALOG_DATASET_IMMUTABLE: "El dataset de un catálogo no se puede cambiar después de crearlo.",
    CATALOG_DATASET_NOT_AVAILABLE: "La organización no tiene ningún dataset disponible para crear catálogos.",
}

STATUS = {CATALOG_DATASET_NOT_AVAILABLE: 409, CATALOG_DATASET_IMMUTABLE: 409}

# Motivo de la politica pura -> codigo estable. Un solo mapa: nadie parsea mensajes.
REASON_TO_CODE = {
    policy.REASON_INVALID_FORMAT: CATALOG_DATASET_INVALID,
    policy.REASON_NO_DEFAULT: CATALOG_DATASET_NOT_AVAILABLE,
    policy.REASON_NOT_IN_ORGANIZATION_ALLOWLIST: CATALOG_DATASET_NOT_ALLOWED,
    policy.REASON_INACTIVE: CATALOG_DATASET_NOT_ALLOWED,
    policy.REASON_FORBIDDEN_DATASET: CATALOG_DATASET_NOT_ALLOWED,
    policy.REASON_NOT_IN_ENVIRONMENT: CATALOG_DATASET_NOT_ALLOWED,
}


class CatalogDatasetRejection(HTTPException):
    """Rechazo con `detail = {"code", "message"}`. 400 por omision (dato de entrada); 409 si es un estado (sin opciones / inmutable). No se escribe nada."""

    def __init__(self, code: str):
        super().__init__(status_code=STATUS.get(code, 400), detail={"code": code, "message": MESSAGES[code]})
        self.code = code


class CatalogDatasetService:
    def __init__(self, client_provider=None, barrier_provider=None):
        self._client_provider = client_provider or (lambda: bigquery_service.client)
        self._barrier_provider = barrier_provider or (lambda: catalog_barrier(Environment.parse(settings.environment)))

    # --- datos -----------------------------------------------------------------------------------------------------------------------

    def load_allowlist(self, organization_id: str) -> list[policy.AllowlistEntry]:
        """Filas de la organizacion (activas e inactivas: el motivo de un rechazo debe poder distinguirse). Tabla inexistente = aun no migrada = sin filas."""

        query = f"""
        SELECT organizacion_id, proyecto_bigquery, dataset_bigquery, es_default, activo
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{ALLOWLIST_TABLE}`
        WHERE organizacion_id = @organizacion_id
        """

        try:
            rows = self._client_provider().query(
                query,
                job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id)]),
            ).result()
        except google_exceptions.NotFound:
            return []

        return [
            policy.AllowlistEntry(r["organizacion_id"], r["proyecto_bigquery"], r["dataset_bigquery"], bool(r["es_default"]), bool(r["activo"]))
            for r in rows
        ]

    def effective_entries(self, organization: dict, organization_id: str) -> list[policy.AllowlistEntry]:
        entries = self.load_allowlist(organization_id)

        if entries:
            return entries

        # Transicion documentada: sin filas, la configuracion actual de la organizacion es su unica opcion (sigue pasando por la barrera).
        logger.warning("Organizacion %s sin filas en la allowlist de datasets: se usa su configuracion actual (transicion).", organization_id)

        return [policy.AllowlistEntry(organization_id, organization.get("proyecto_bigquery") or "", organization.get("dataset_catalogos") or "", True, True)]

    def dataset_exists(self, project: str, dataset: str) -> bool:
        """Existencia real con el cliente gobernado (la guardia de entorno corre antes de salir). Solo se llama DESPUES de la politica. No se puede verificar = no existe (falla cerrada)."""

        try:
            self._client_provider().get_dataset(f"{project}.{dataset}")
            return True
        except (google_exceptions.NotFound, google_exceptions.Forbidden, google_exceptions.Unauthorized, google_exceptions.BadRequest):
            return False

    # --- API -------------------------------------------------------------------------------------------------------------------------

    def resolve(self, organization: dict, organization_id: str, requested_dataset) -> tuple[str, str]:
        """(proyecto, dataset) destino de un catalogo NUEVO, o `CatalogDatasetRejection`. `requested_dataset=None` = el cliente no eligio: se usa el default. El proyecto es siempre el de la organizacion."""

        if requested_dataset is not None and not isinstance(requested_dataset, str):
            raise CatalogDatasetRejection(CATALOG_DATASET_INVALID)

        entries = self.effective_entries(organization, organization_id)
        decision = policy.evaluate_catalog_dataset(
            organization_id, organization.get("proyecto_bigquery") or "", entries, requested_dataset, self._barrier_provider(),
        )

        if not decision.allowed:
            raise CatalogDatasetRejection(REASON_TO_CODE[decision.reason])

        if not self.dataset_exists(decision.project, decision.dataset):
            raise CatalogDatasetRejection(CATALOG_DATASET_NOT_FOUND)

        return decision.project, decision.dataset

    def _current_organization_config(self, organization_id: str) -> tuple[str, str]:
        rows = self._client_provider().query(
            f"""
            SELECT proyecto_bigquery, dataset_catalogos
            FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones`
            WHERE organizacion_id = @organizacion_id AND activo = TRUE
            LIMIT 1
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id)]),
        ).result()

        for found in rows:
            return found["proyecto_bigquery"] or "", found["dataset_catalogos"] or ""

        raise HTTPException(status_code=404, detail="Organizacion no encontrada")

    def validate_organization_write(self, organization_id: str | None, project, dataset) -> tuple[str, str]:
        """D13, estricto al ESCRIBIR: valida la pareja FINAL (`proyecto_bigquery`, `dataset_catalogos`) de una organizacion y la devuelve. Alta: `organization_id=None`, ambos obligatorios.
        Edicion: un valor ausente (None) conserva el actual, y se valida el estado resultante, no solo lo enviado. Nunca se llama al LEER (compatible on read).

        Una edicion que deja la pareja IGUAL a la guardada no se valida: una organizacion historica fuera de la politica sigue pudiendo cambiar nombre, colores, FTP... sin una migracion accidental.
        Cualquier CAMBIO de la pareja debe terminar valido: formato -> no prohibido -> barrera del entorno -> coherencia con la allowlist -> y solo entonces la existencia real (`get_dataset`).

        Coherencia con la allowlist (la fuente de verdad una vez migrada; se administra por script/SQL, D14): si la organizacion YA tiene filas activas, su proyecto debe ser el de esas filas y su
        `dataset_catalogos` debe ser el default activo; si no, el cambio se rechaza (CATALOG_DATASET_NOT_ALLOWED) en vez de dejar dos defaults distintos. Sin filas, la configuracion de la organizacion
        es la unica fuente (transicion). No se sincroniza nada automaticamente."""

        current = None

        if organization_id is not None:
            current = self._current_organization_config(organization_id)
            project = current[0] if project is None else project
            dataset = current[1] if dataset is None else dataset

        for value in (project, dataset):
            if not isinstance(value, str):
                raise CatalogDatasetRejection(CATALOG_DATASET_INVALID)

        if current is not None and (project, dataset) == current:
            return project, dataset

        decision = policy.evaluate_organization_config(project, dataset, self._barrier_provider())

        if not decision.allowed:
            raise CatalogDatasetRejection(REASON_TO_CODE[decision.reason])

        if organization_id is not None:
            active = [entry for entry in self.load_allowlist(organization_id) if entry.activo]

            if active:
                defaults = [entry for entry in active if entry.es_default]

                if any(entry.proyecto_bigquery != project for entry in active) or len(defaults) != 1 or defaults[0].dataset_bigquery != dataset:
                    raise CatalogDatasetRejection(CATALOG_DATASET_NOT_ALLOWED)

        if not self.dataset_exists(project, dataset):
            raise CatalogDatasetRejection(CATALOG_DATASET_NOT_FOUND)

        return project, dataset

    def options(self, organization: dict, organization_id: str) -> dict:
        """Opciones para la UI: SOLO filas activas de la allowlist que pasan la politica y existen. No enumera BigQuery. Una fila permitida cuyo dataset no existe se omite (aviso interno,
        sin romper la lista). Sin ninguna opcion valida -> CATALOG_DATASET_NOT_AVAILABLE (nunca un fallback a otro dataset)."""

        project = organization.get("proyecto_bigquery") or ""
        entries = self.effective_entries(organization, organization_id)
        barrier = self._barrier_provider()
        datasets = []

        for entry in sorted(entries, key=lambda e: (not e.es_default, e.dataset_bigquery)):
            decision = policy.evaluate_catalog_dataset(organization_id, project, entries, entry.dataset_bigquery, barrier)

            if not decision.allowed:
                continue

            if not self.dataset_exists(decision.project, decision.dataset):
                logger.warning("Dataset de la allowlist de la organizacion %s no existe o no se pudo verificar; no se ofrece.", organization_id)
                continue

            datasets.append({"dataset": decision.dataset, "is_default": bool(entry.es_default)})

        if not datasets:
            raise CatalogDatasetRejection(CATALOG_DATASET_NOT_AVAILABLE)

        return {"project": project, "datasets": datasets}


catalog_dataset_service = CatalogDatasetService()
