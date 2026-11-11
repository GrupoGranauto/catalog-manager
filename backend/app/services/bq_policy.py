"""A-09: politica de costo y volumen de las consultas BigQuery de Catalog Manager.

Tres piezas, todas centralizadas:

1. `QueryLimits`: presupuestos (maximum_bytes_billed) y topes de volumen, validados al
   arrancar (un valor invalido o "ilimitado" impide iniciar: nunca se elimina el limite).
2. `build_job_config`: arma el QueryJobConfig de una operacion de datos con su presupuesto y
   sus etiquetas.
3. `GovernedClient`: envuelve al cliente de BigQuery para que TODA consulta tenga
   maximum_bytes_billed (lecturas y DML) y etiquetas, aunque quien la escriba no use el
   helper, y para que exceder el presupuesto sea un error controlado y no un 500.

BigQuery factura por bytes LEIDOS: `LIMIT`/`WHERE` no reducen lo que se escanea en una tabla
sin particiones. Por eso el presupuesto es la proteccion real contra un escaneo imprevisto; la
paginacion protege la memoria y el tiempo de respuesta.
"""

import logging
import re

from fastapi import HTTPException
from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

MiB = 1024 * 1024
GiB = 1024 * MiB
MAX_CONFIGURABLE_BYTES = 1024 * GiB          # 1 TiB: cota para valores de entorno

APP_LABEL = "catalog-manager"
_LABEL_RE = re.compile(r"[a-z0-9_-]{1,63}")

MSG_BUDGET_EXCEEDED = "La consulta excede el límite permitido"


class QueryLimits(BaseSettings):
    """Valores por defecto sensatos; cada uno se puede ajustar con una variable de entorno
    (mismo nombre en mayusculas). Todos deben ser enteros positivos y acotados."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Presupuestos de bytes facturados por consulta -----------------------------
    # Metadatos del propio sistema (catalogos, usuarios, auditoria): tablas pequenas.
    bq_metadata_max_bytes: int = Field(100 * MiB, gt=0, le=MAX_CONFIGURABLE_BYTES)
    # Una pagina de registros ejecuta ORDER BY sobre las columnas de la tabla: lee la tabla.
    bq_list_max_bytes: int = Field(1 * GiB, gt=0, le=MAX_CONFIGURABLE_BYTES)
    bq_count_max_bytes: int = Field(1 * GiB, gt=0, le=MAX_CONFIGURABLE_BYTES)
    # Detalle: SELECT * ... WHERE registro_id = @id LIMIT 1 (columnar: lee todas las columnas).
    bq_detail_max_bytes: int = Field(1 * GiB, gt=0, le=MAX_CONFIGURABLE_BYTES)
    # Valores distintos de UNA columna: lee solo esa columna.
    bq_distinct_max_bytes: int = Field(512 * MiB, gt=0, le=MAX_CONFIGURABLE_BYTES)
    # Busqueda de duplicados: solo columnas clave + registro_id, por lotes.
    bq_duplicate_max_bytes: int = Field(512 * MiB, gt=0, le=MAX_CONFIGURABLE_BYTES)
    # Exportacion explicita: es la operacion mas pesada permitida.
    bq_export_max_bytes: int = Field(2 * GiB, gt=0, le=MAX_CONFIGURABLE_BYTES)
    # INSERT/UPDATE/DELETE por registro: BigQuery lee la tabla para localizar el registro.
    bq_dml_max_bytes: int = Field(2 * GiB, gt=0, le=MAX_CONFIGURABLE_BYTES)

    # --- Volumen ---------------------------------------------------------------------
    default_page_size: int = Field(50, ge=1, le=1000)
    max_page_size: int = Field(200, ge=1, le=1000)
    max_export_rows: int = Field(50_000, ge=1, le=1_000_000)

    @model_validator(mode="after")
    def check_consistency(self):
        if self.default_page_size > self.max_page_size:
            raise ValueError("DEFAULT_PAGE_SIZE no puede superar MAX_PAGE_SIZE")

        return self


limits = QueryLimits()

# Constantes (no se esperan cambios por entorno; se documentan en docs/consultas-bigquery.md).
MAX_OFFSET = 1_000_000                # OFFSET maximo aceptado: mas alla, usar busqueda/filtros
MAX_SEARCH_LENGTH = 200
MAX_FILTERS_PARAM_LENGTH = 8_000      # la URL (GET) no debe crecer sin control
MAX_FILTERS = 50
MAX_FILTER_VALUES = 200               # valores elegidos por filtro de columna
MAX_DISTINCT_VALUES = 1_000           # valores distintos que se devuelven por columna
MAX_EXPORT_CELLS = 1_000_000          # filas x columnas del archivo exportado (memoria)
DUPLICATE_BATCH_SIZE = 5_000          # claves distintas por consulta de duplicados
MAX_AUDIT_LIMIT = 500

# --- Operaciones (valor de la etiqueta `operation`) --------------------------------------

OP_LIST = "list-records"
OP_COUNT = "count-records"
OP_DETAIL = "get-record"
OP_DISTINCT = "distinct-values"
OP_EXPORT = "export-records"
OP_DUPLICATES = "duplicate-lookup"
OP_METADATA = "metadata-read"
OP_DATA_READ = "data-read"
OP_RECORD_INSERT = "record-insert"
OP_RECORD_UPDATE = "record-update"
OP_RECORD_DELETE = "record-delete"
OP_IMPORT_INSERT = "import-insert"
OP_IMPORT_UPDATE = "import-update"
OP_FIELD_BATCH = "field-batch-create"     # transaccion de la creacion de campos por lote
OP_DML = "dml"
OP_DDL = "ddl"

BUDGETS = {
    OP_LIST: lambda: limits.bq_list_max_bytes,
    OP_COUNT: lambda: limits.bq_count_max_bytes,
    OP_DETAIL: lambda: limits.bq_detail_max_bytes,
    OP_DISTINCT: lambda: limits.bq_distinct_max_bytes,
    OP_EXPORT: lambda: limits.bq_export_max_bytes,
    OP_DUPLICATES: lambda: limits.bq_duplicate_max_bytes,
    OP_METADATA: lambda: limits.bq_metadata_max_bytes,
    OP_DATA_READ: lambda: limits.bq_list_max_bytes,
}


def safe_label_value(value) -> str | None:
    """Valor valido como etiqueta de BigQuery (minusculas, digitos, '_' y '-', max. 63) o None."""

    text = str(value or "").strip().lower().replace(" ", "-")

    return text if _LABEL_RE.fullmatch(text) else None


def job_labels(operation: str, organization_id=None, catalog_id=None) -> dict:
    """app=catalog-manager, operation=<op> y, si son seguros, organization / catalog (ids,
    nunca correos, nombres ni datos de registros)."""

    labels = {"app": APP_LABEL, "operation": safe_label_value(operation) or "unknown"}

    for key, value in (("organization", organization_id), ("catalog", catalog_id)):
        safe = safe_label_value(value)

        if safe:
            labels[key] = safe

    return labels


def build_job_config(
    operation: str,
    *,
    query_parameters=None,
    max_bytes: int | None = None,
    kind: str = "read",
    organization_id=None,
    catalog_id=None,
) -> bigquery.QueryJobConfig:
    """QueryJobConfig de una operacion de datos: parametros + presupuesto + etiquetas.

    kind="read" -> presupuesto de la operacion; kind="dml" -> presupuesto de DML.
    (DDL no lleva presupuesto: no escanea datos.)
    """

    config = bigquery.QueryJobConfig(query_parameters=list(query_parameters or []))

    if kind == "dml":
        config.maximum_bytes_billed = max_bytes or limits.bq_dml_max_bytes
    elif kind == "read":
        budget = max_bytes or BUDGETS.get(operation, BUDGETS[OP_DATA_READ])()
        config.maximum_bytes_billed = budget

    config.labels = job_labels(operation, organization_id, catalog_id)

    return config


# --- Errores de presupuesto --------------------------------------------------------------


class QueryBudgetExceeded(HTTPException):
    """La consulta supera su presupuesto de bytes (422, mensaje generico)."""

    def __init__(self):
        super().__init__(status_code=422, detail=MSG_BUDGET_EXCEEDED)


def is_budget_error(error: Exception) -> bool:
    if not isinstance(error, google_exceptions.GoogleAPICallError):
        return False

    reasons = [str(item.get("reason", "")) for item in (getattr(error, "errors", None) or [])
               if isinstance(item, dict)]

    return "bytesBilledLimitExceeded" in reasons or "bytes billed" in str(error).lower()


# --- Cliente con politica ----------------------------------------------------------------


def statement_kind(sql: str) -> str:
    """read | dml | ddl segun la primera palabra de la sentencia (ignora comentarios)."""

    text = re.sub(r"(--[^\n]*\n)|(/\*.*?\*/)", " ", sql, flags=re.DOTALL).lstrip(" \t\r\n(")
    first = text.split(None, 1)[0].upper() if text.strip() else ""

    if first in ("INSERT", "UPDATE", "DELETE", "MERGE"):
        return "dml"

    if first in ("CREATE", "ALTER", "DROP", "TRUNCATE"):
        return "ddl"

    return "read"


class GovernedJob:
    """Delega en el job real; `result()` traduce el exceso de presupuesto a un error controlado."""

    def __init__(self, job, operation: str):
        self._job = job
        self._operation = operation

    def result(self, *args, **kwargs):
        try:
            return self._job.result(*args, **kwargs)
        except google_exceptions.GoogleAPICallError as error:
            if is_budget_error(error):
                # El detalle (bytes, SQL, ids) solo va al log del servidor.
                logger.warning("Consulta rechazada por presupuesto de bytes (operacion=%s): %s",
                               self._operation, error)
                raise QueryBudgetExceeded() from error

            raise

    def __getattr__(self, name):
        return getattr(self._job, name)


class GovernedClient:
    """Envuelve bigquery.Client. Toda `query()` sale con maximum_bytes_billed y etiquetas; lo
    ya configurado por el llamador (operacion, presupuesto especifico) se respeta."""

    def __init__(self, client, metadata_dataset: str, sql_guard=None, ref_guard=None, base_labels=None, dataset_guard=None):
        self._client = client
        # F-A: guardia de `get_dataset` (recibe la referencia `proyecto.dataset`); sin ella se falla cerrado.
        self._dataset_guard = dataset_guard
        # A-25: etiquetas de baja cardinalidad para atribuir costos (application, environment); nunca ids ni PII.
        self._base_labels = {k: v for k, v in (base_labels or {}).items() if safe_label_value(v)}
        self._metadata_mark = f".{metadata_dataset}."
        # A-21: comprueba que la consulta / tabla pertenezca al entorno activo ANTES de salir a BigQuery.
        self._sql_guard = sql_guard
        self._ref_guard = ref_guard

    def get_table(self, table, *args, **kwargs):
        if self._ref_guard is not None and isinstance(table, str):
            self._ref_guard(table)

        return self._client.get_table(table, *args, **kwargs)

    def get_dataset(self, dataset_ref, *args, **kwargs):
        """F-A: solo se consulta un dataset del entorno activo (no hay guardia = bloqueado). El orden de validacion
        (formato -> organizacion -> allowlist -> barrera) lo aplica quien llama ANTES de usar este metodo."""

        if self._dataset_guard is None or not isinstance(dataset_ref, str):
            raise PermissionError("get_dataset exige una referencia 'proyecto.dataset' y una guardia de entorno.")

        self._dataset_guard(dataset_ref)

        return self._client.get_dataset(dataset_ref, *args, **kwargs)

    def list_datasets(self, *args, **kwargs):
        """F-A: el listado de datasets de un proyecto queda BLOQUEADO (expondria datasets ajenos al entorno). Las
        opciones para el usuario saldran de la allowlist (F-B), no de BigQuery."""

        raise PermissionError("list_datasets no esta permitido: las opciones salen de la allowlist de la organizacion.")

    def delete_table(self, table, *args, **kwargs):
        # A-28: el borrado fisico usa la API estructurada (no SQL con la referencia incrustada) y pasa por la
        # guardia de entorno de A-21 como cualquier otra operacion.
        if self._ref_guard is not None and isinstance(table, str):
            self._ref_guard(table)

        return self._client.delete_table(table, *args, **kwargs)

    def query(self, query, job_config=None, **kwargs):
        if self._sql_guard is not None:
            self._sql_guard(query)

        config =job_config if job_config is not None else bigquery.QueryJobConfig()
        kind = statement_kind(query)
        labels = dict(config.labels or {})
        operation = labels.get("operation")

        if kind == "read":
            if config.maximum_bytes_billed is None:
                metadata = self._metadata_mark in query
                config.maximum_bytes_billed = (
                    limits.bq_metadata_max_bytes if metadata else limits.bq_list_max_bytes
                )

            operation = operation or (
                OP_METADATA if self._metadata_mark in query else OP_DATA_READ
            )

        elif kind == "dml":
            if config.maximum_bytes_billed is None:
                config.maximum_bytes_billed = limits.bq_dml_max_bytes

            operation = operation or OP_DML

        else:
            operation = operation or OP_DDL

        for key, value in self._base_labels.items():
            labels.setdefault(key, value)

        labels.setdefault("app", APP_LABEL)
        labels["operation"] = safe_label_value(operation) or "unknown"
        config.labels = labels

        return GovernedJob(self._client.query(query, job_config=config, **kwargs), operation)

    def __getattr__(self, name):
        return getattr(self._client, name)
