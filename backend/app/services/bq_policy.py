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
import time

from fastapi import HTTPException
from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.utils import perf

logger = logging.getLogger(__name__)

MiB = 1024 * 1024
GiB = 1024 * MiB
MAX_CONFIGURABLE_BYTES = 1024 * GiB          # 1 TiB: cota para valores de entorno

APP_LABEL = "catalog-manager"
# ADR-LK-002: TODO job que emite esta version la lleva; la barrera de activacion rechaza si la identidad de la app aun emite jobs sin ella (instancia anterior viva).
PROTOCOL_LABEL, PROTOCOL_VALUE = "cm_protocol", "lk2"
_LABEL_RE = re.compile(r"[a-z0-9_-]{1,63}")

MSG_BUDGET_EXCEEDED = "La consulta excede el límite permitido"
MSG_QUERY_TIMEOUT = "La consulta tardó demasiado. Intenta de nuevo."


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

    # --- Tiempo -----------------------------------------------------------------------
    # F18: tope EN BIGQUERY (job_timeout_ms) de una lectura de UNA sentencia SELECT. 0 = sin tope (comportamiento anterior).
    # Nunca se aplica a DML, DDL, transacciones ni scripts: cortar una escritura dejaria su resultado sin conocer.
    bq_read_job_timeout_seconds: int = Field(0, ge=0, le=600)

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
OP_RECORD_SEAL = "record-op-seal"          # E2: sello de cierre de un alta idempotente (no escribe datos)
OP_RECORD_VERIFY = "record-op-verify"      # E2: comprobacion de la fila de un alta con resultado ambiguo
OP_AUDIT_VERIFY = "audit-verify"           # E2: ¿consta ya el evento? (nunca escribe)
OP_AUDIT_RECONCILE = "audit-reconcile"     # E2: conciliacion de CREATE_RECORD (lecturas acotadas y turno horario)
OP_RECORD_UPDATE = "record-update"
OP_RECORD_DELETE = "record-delete"
OP_IMPORT_INSERT = "import-insert"
OP_IMPORT_UPDATE = "import-update"
OP_FIELD_BATCH = "field-batch-create"     # transaccion de la creacion de campos por lote
OP_CATALOG_IDENTITY = "catalog-identity"  # transaccion de unicidad de identidad: crear / reactivar un catalogo
OP_REFERENCE_KEY = "reference-key"        # CAT-LOOKUP: transaccion de declaracion / retiro de llave de referencia (con tablas de control)
OP_REFERENCE_CONTROL = "reference-control"  # CAT-LOOKUP: creacion / diagnostico / eliminacion de tablas de control de referencias
OP_REFERENCE_OPTIONS = "reference-options"  # CAT-LOOKUP etapa 3: una pagina de opciones del selector de un campo REFERENCIA
OP_IMAGE_OPERATION = "image-operation"     # E3: registro de operaciones con fotografia
OP_DML = "dml"
OP_DDL = "ddl"

REFERENCE_OPTIONS_MAX_BYTES = 512 * 1024 * 1024          # el origen admite como maximo 50 000 registros activos

BUDGETS = {
    OP_REFERENCE_OPTIONS: lambda: REFERENCE_OPTIONS_MAX_BYTES,
    OP_LIST: lambda: limits.bq_list_max_bytes,
    OP_COUNT: lambda: limits.bq_count_max_bytes,
    OP_DETAIL: lambda: limits.bq_detail_max_bytes,
    OP_DISTINCT: lambda: limits.bq_distinct_max_bytes,
    OP_EXPORT: lambda: limits.bq_export_max_bytes,
    OP_DUPLICATES: lambda: limits.bq_duplicate_max_bytes,
    OP_METADATA: lambda: limits.bq_metadata_max_bytes,
    OP_DATA_READ: lambda: limits.bq_list_max_bytes,
    # E2: cada lectura de la conciliacion y de la comprobacion de auditoria tiene su propio techo de bytes (se lee solo lo necesario).
    OP_AUDIT_VERIFY: lambda: limits.bq_duplicate_max_bytes,
    OP_AUDIT_RECONCILE: lambda: limits.bq_duplicate_max_bytes,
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


class QueryTimedOut(HTTPException):
    """La lectura supero el tope de tiempo y BigQuery cancelo el trabajo (504, mensaje generico)."""

    def __init__(self):
        super().__init__(status_code=504, detail=MSG_QUERY_TIMEOUT)


def is_job_timeout(error: Exception) -> bool:
    # Con el tope apagado no se traduce nada: el error sigue como antes.
    if not limits.bq_read_job_timeout_seconds or not isinstance(error, google_exceptions.GoogleAPICallError):
        return False

    return "job timed out" in str(error).lower()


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


# --- PERF-2: clasificacion ESTRICTA de lecturas de un solo viaje ---------------------------------
# `statement_kind` no sirve como criterio: clasifica como "read" cualquier cosa que no sea DML/DDL (BEGIN
# TRANSACTION, DECLARE, CALL, EXPORT DATA, scripts...). La ruta de un solo viaje solo se usa cuando la sentencia es
# inequivocamente UNA sola SELECT o WITH ... SELECT. Ante cualquier ambiguedad se devuelve False (camino actual).

_SQL_TOKEN_RE = re.compile(r"\(|\)|[A-Za-z_][A-Za-z_0-9]*|[^\s]")


def _mask_sql(sql: str) -> str | None:
    """Sustituye comentarios, cadenas y identificadores entre comillas inversas por marcadores neutros (para que un
    ';' o una palabra como DELETE dentro de ellos no se confunda con SQL). None = ambiguo (literal sin cerrar,
    cadena `raw`...): quien llama debe usar el camino actual."""

    out = []
    i, n = 0, len(sql)

    while i < n:
        char = sql[i]

        if char == "#" or sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end == -1 else end
            out.append(" ")
            continue

        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)

            if end == -1:
                return None

            i = end + 2
            out.append(" ")
            continue

        if char in ("'", '"'):
            # Prefijos r/R (cadenas raw) o pegados a un identificador: no se interpretan (ambiguo).
            if i > 0 and (sql[i - 1].isalnum() or sql[i - 1] == "_"):
                return None

            triple = char * 3

            if sql.startswith(triple, i):
                j = i + 3

                while j < n and not sql.startswith(triple, j):
                    j += 2 if sql[j] == "\\" else 1

                if j >= n:
                    return None

                i = j + 3
            else:
                j = i + 1

                while j < n and sql[j] != char:
                    if sql[j] == "\n":
                        return None

                    j += 2 if sql[j] == "\\" else 1

                if j >= n:
                    return None

                i = j + 1

            out.append(" S ")
            continue

        if char == "`":
            j = i + 1

            while j < n and sql[j] != "`":
                j += 2 if sql[j] == "\\" else 1

            if j >= n:
                return None

            i = j + 1
            out.append(" _ ")
            continue

        out.append(char)
        i += 1

    return "".join(out)


def is_strict_single_select(sql) -> bool:
    """True solo si `sql` es UNA sentencia SELECT o WITH ... SELECT (sin `;`, sin scripts, sin transacciones, sin
    DML/DDL). Cualquier duda -> False (camino actual)."""

    if not isinstance(sql, str) or not sql.strip():
        return False

    try:
        text = _mask_sql(sql)

        if text is None or ";" in text:
            return False

        head = re.match(r"[\s(]*([A-Za-z_]+)", text)

        if head is None:
            return False

        first = head.group(1).upper()

        if first == "SELECT":
            return True

        if first != "WITH" or not text.lstrip().upper().startswith("WITH"):
            return False

        # WITH ...: la sentencia principal es la primera palabra de nivel 0 que sigue a un ")" (fin de un CTE); debe ser SELECT.
        depth, previous = 0, ""

        for token in _SQL_TOKEN_RE.findall(text):
            if token == "(":
                depth += 1
            elif token == ")":
                depth -= 1

                if depth < 0:
                    return False
            elif depth == 0 and previous == ")" and token[0].isalpha() and token.upper() != "AS":
                return token.upper() == "SELECT"

            previous = token

        return False
    except Exception:
        return False


def _job_stats(job) -> dict:
    """PERF-1: estadisticas del job ya terminado (solo lectura de campos locales; sin llamadas de red)."""

    stats = {}

    try:
        processed = getattr(job, "total_bytes_processed", None)
        stats["bytes_processed"] = int(processed) if isinstance(processed, (int, float)) else None
        stats["cache_hit"] = bool(getattr(job, "cache_hit", False))
        started, ended = getattr(job, "started", None), getattr(job, "ended", None)

        if started is not None and ended is not None:
            stats["bq_server_ms"] = round((ended - started).total_seconds() * 1000.0, 1)
    except Exception:
        pass

    return stats


class _TimedRows:
    """PERF-1: delega TODO en el iterador de filas real; solo mide el tiempo que `next()` tarda en traer paginas (llamadas de red).
    Los `next()` rapidos (filas ya en memoria) no generan intervalos."""

    SLOW_FETCH_SECONDS = 0.001

    def __init__(self, rows, entry: dict):
        self._rows = rows
        self._entry = entry

    def __iter__(self):
        timing = perf.current()
        iterator = iter(self._rows)

        while True:
            start = time.perf_counter()

            try:
                row = next(iterator)
            except StopIteration:
                self._account(timing, start)
                return

            self._account(timing, start)

            yield row

    def _account(self, timing, start: float) -> None:
        end = time.perf_counter()

        if timing is None or end - start < self.SLOW_FETCH_SECONDS:
            return

        timing.add_interval(perf.CAT_BIGQUERY, start, end)
        self._entry["rows_ms"] = round(self._entry.get("rows_ms", 0.0) + (end - start) * 1000.0, 1)
        self._entry["duration_ms"] = round(self._entry.get("duration_ms", 0.0) + (end - start) * 1000.0, 1)

    def __getattr__(self, name):
        return getattr(self._rows, name)


class GovernedJob:
    """Delega en el job real; `result()` traduce el exceso de presupuesto a un error controlado."""

    def __init__(self, job, operation: str, timing_entry: dict | None = None):
        self._job = job
        self._operation = operation
        self._timing_entry = timing_entry

    def result(self, *args, **kwargs):
        # PERF-1: tiempo de espera del resultado (no altera la semantica de result()).
        wait_start = time.perf_counter()
        ok = True

        try:
            rows = self._result_checked(*args, **kwargs)
        except BaseException:
            ok = False
            raise
        finally:
            self._record_wait(wait_start, ok)

        # La primera pagina de filas se descarga al ITERAR (otra ida y vuelta): se mide sin cambiar lo que se devuelve.
        if self._timing_entry is not None and perf.current() is not None and rows is not None:
            return _TimedRows(rows, self._timing_entry)

        return rows

    def _record_wait(self, wait_start: float, ok: bool) -> None:
        # Medir nunca rompe una consulta: cualquier fallo de la propia medicion se ignora.
        try:
            self._record_wait_unsafe(wait_start, ok)
        except Exception:
            pass

    def _record_wait_unsafe(self, wait_start: float, ok: bool) -> None:
        timing = perf.current()
        entry = self._timing_entry

        if timing is None or entry is None or entry.get("waited"):
            return

        entry["waited"] = True
        now = time.perf_counter()
        timing.add_interval(perf.CAT_BIGQUERY, wait_start, now)
        entry["wait_ms"] = round((now - wait_start) * 1000.0, 1)
        entry["duration_ms"] = round(entry["submit_ms"] + entry["wait_ms"], 1)
        entry["ok"] = entry["ok"] and ok

        if not ok:
            timing.bump("bq_errors")

        stats = _job_stats(self._job)
        entry.update(stats)

        if stats.get("bytes_processed"):
            timing.bump("bq_bytes_processed", stats["bytes_processed"])

        if stats.get("cache_hit"):
            timing.bump("bq_cache_hits")

    def _result_checked(self, *args, **kwargs):
        try:
            return self._job.result(*args, **kwargs)
        except google_exceptions.GoogleAPICallError as error:
            if is_budget_error(error):
                # El detalle (bytes, SQL, ids) solo va al log del servidor.
                logger.warning("Consulta rechazada por presupuesto de bytes (operacion=%s): %s",
                               self._operation, error)
                raise QueryBudgetExceeded() from error

            if is_job_timeout(error):
                logger.warning("Consulta cancelada por tiempo (operacion=%s)", self._operation)
                raise QueryTimedOut() from error

            raise

    def __getattr__(self, name):
        return getattr(self._job, name)


class GovernedSingleTripJob:
    """PERF-2: lectura de UN SOLO viaje (`Client.query_and_wait`) con la misma interfaz que usan los llamadores de un
    SELECT: `result()` sin argumentos. `query()` no sale a la red; `result()` ejecuta la consulta (mismo SQL, misma
    configuracion: etiquetas, maximum_bytes_billed, parametros; `retry`/`job_retry`/timeout por omision, iguales a los
    de `query()`). Cada `result()` ejecuta de nuevo la consulta (no se cachea). Con argumentos en `result()` o ante
    cualquier otra necesidad se usa el camino actual. Sin `cache_hit` ni tiempos internos del job: obtenerlos
    costaria un viaje extra y no se hace (PERF-1 los omite en este camino)."""

    def __init__(self, client, query: str, config, kwargs: dict, operation: str, timing_entry: dict | None, governed: "GovernedClient"):
        self._client = client
        self._query = query
        self._config = config
        self._kwargs = kwargs
        self._operation = operation
        self._timing_entry = timing_entry
        self._governed = governed

    def result(self, *args, **kwargs):
        if args or kwargs:
            return self._classic_result(*args, **kwargs)

        start = time.perf_counter()

        try:
            rows = self._client.query_and_wait(self._query, job_config=self._config, **self._kwargs)
        except google_exceptions.GoogleAPICallError as error:
            self._record(start, ok=False, rows=None)

            if is_budget_error(error):
                # El detalle (bytes, SQL, ids) solo va al log del servidor.
                logger.warning("Consulta rechazada por presupuesto de bytes (operacion=%s): %s", self._operation, error)
                raise QueryBudgetExceeded() from error

            if is_job_timeout(error):
                logger.warning("Consulta cancelada por tiempo (operacion=%s)", self._operation)
                raise QueryTimedOut() from error

            raise
        except BaseException:
            self._record(start, ok=False, rows=None)
            raise

        self._record(start, ok=True, rows=rows)

        if self._timing_entry is not None and perf.current() is not None and rows is not None:
            return _TimedRows(rows, self._timing_entry)

        return rows

    def _classic_result(self, *args, **kwargs):
        entry = self._timing_entry
        submit_start = time.perf_counter()

        try:
            job = self._client.query(self._query, job_config=self._config, **self._kwargs)
        except BaseException:
            GovernedClient._timing_submitted(entry, submit_start, ok=False)
            raise

        GovernedClient._timing_submitted(entry, submit_start, ok=True)

        return GovernedJob(job, self._operation, entry).result(*args, **kwargs)

    def _record(self, start: float, ok: bool, rows) -> None:
        # Medir nunca rompe una consulta: cualquier fallo de la propia medicion se ignora.
        try:
            timing = perf.current()
            entry = self._timing_entry

            if timing is None or entry is None or entry.get("waited"):
                return

            entry["waited"] = True
            now = time.perf_counter()
            timing.add_interval(perf.CAT_BIGQUERY, start, now)
            entry["wait_ms"] = round((now - start) * 1000.0, 1)
            entry["duration_ms"] = entry["wait_ms"]
            entry["path"] = "single_trip"
            entry["ok"] = entry["ok"] and ok

            if not ok:
                timing.bump("bq_errors")
                return

            processed = getattr(rows, "total_bytes_processed", None)

            if isinstance(processed, (int, float)):
                entry["bytes_processed"] = int(processed)

                if processed:
                    timing.bump("bq_bytes_processed", int(processed))
        except Exception:
            pass

    def __getattr__(self, name):
        # Un SELECT no usa otras propiedades del job (solo DML las usa, y no pasa por esta ruta).
        raise AttributeError(f"'{name}' no esta disponible en una lectura de un solo viaje")


# Argumentos de `query()` que `query_and_wait()` acepta con el mismo significado; cualquier otro -> camino actual.
_SINGLE_TRIP_KWARGS = {"location", "project"}


_OWN_JOB_ID = re.compile(r"cm_ins_v1_[0-9a-f]{40}_a[1-9]|cm_aud_v1_[0-9a-f]{40}_a(?:[1-9]|1[0-9]|20)")


class GovernedClient:
    """Envuelve bigquery.Client. Toda `query()` sale con maximum_bytes_billed y etiquetas; lo
    ya configurado por el llamador (operacion, presupuesto especifico) se respeta."""

    def __init__(self, client, metadata_dataset: str, sql_guard=None, ref_guard=None, base_labels=None, dataset_guard=None,
                 single_round_trip_reads: bool = False, jobs_project: str | None = None):
        self._client = client
        # E2: proyecto de jobs de este entorno. Sin el, `get_job` se bloquea (falla cerrado).
        self._jobs_project = jobs_project
        # PERF-2: lecturas SELECT/WITH de una sola sentencia en un solo viaje (apagado por omision = camino actual exacto).
        self._single_round_trip_reads = bool(single_round_trip_reads)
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

        with perf.span(perf.CAT_BIGQUERY, "get_table", kind="api"):
            self._count_api_call()
            return self._client.get_table(table, *args, **kwargs)

    @staticmethod
    def _count_api_call() -> None:
        timing = perf.current()

        if timing is not None:
            timing.bump("bq_queries")

    def get_dataset(self, dataset_ref, *args, **kwargs):
        """F-A: solo se consulta un dataset del entorno activo (no hay guardia = bloqueado). El orden de validacion
        (formato -> organizacion -> allowlist -> barrera) lo aplica quien llama ANTES de usar este metodo."""

        if self._dataset_guard is None or not isinstance(dataset_ref, str):
            raise PermissionError("get_dataset exige una referencia 'proyecto.dataset' y una guardia de entorno.")

        self._dataset_guard(dataset_ref)

        with perf.span(perf.CAT_BIGQUERY, "get_dataset", kind="api"):
            self._count_api_call()
            return self._client.get_dataset(dataset_ref, *args, **kwargs)

    def get_job(self, job_id, *, project=None, location=None, **kwargs):
        """E2: solo jobs PROPIOS de idempotencia, en el proyecto de jobs del entorno y con region explicita. Sin esta definicion `__getattr__` exponia el `get_job` crudo, sin guarda."""

        if not self._jobs_project or project != self._jobs_project:
            raise PermissionError("get_job exige el proyecto de jobs del entorno.")

        if not location or not isinstance(job_id, str) or not _OWN_JOB_ID.fullmatch(job_id):
            raise PermissionError("get_job exige region explicita y un job propio de idempotencia.")

        with perf.span(perf.CAT_BIGQUERY, "get_job", kind="api"):
            self._count_api_call()
            return self._client.get_job(job_id, project=project, location=location, **kwargs)

    def list_datasets(self, *args, **kwargs):
        """F-A: el listado de datasets de un proyecto queda BLOQUEADO (expondria datasets ajenos al entorno). Las
        opciones para el usuario saldran de la allowlist (F-B), no de BigQuery."""

        raise PermissionError("list_datasets no esta permitido: las opciones salen de la allowlist de la organizacion.")

    def create_table(self, table, *args, **kwargs):
        """CAT-LOOKUP: las tablas creadas por la API (staging de importacion) pasan por la guardia de entorno de A-21."""

        if self._ref_guard is not None:
            self._ref_guard(table if isinstance(table, str) else f"{table.project}.{table.dataset_id}.{table.table_id}")

        with perf.span(perf.CAT_BIGQUERY, "create_table", kind="api"):
            self._count_api_call()
            return self._client.create_table(table, *args, **kwargs)

    def load_table_from_file(self, file_obj, destination, *args, **kwargs):
        if self._ref_guard is not None:
            self._ref_guard(str(destination))

        config = kwargs.get("job_config") or bigquery.LoadJobConfig()
        config.labels = {"app": APP_LABEL, **(config.labels or {}), PROTOCOL_LABEL: PROTOCOL_VALUE}
        kwargs["job_config"] = config

        with perf.span(perf.CAT_BIGQUERY, "load_table", kind="api"):
            self._count_api_call()
            return self._client.load_table_from_file(file_obj, destination, *args, **kwargs)

    def delete_table(self, table, *args, **kwargs):
        # A-28: el borrado fisico usa la API estructurada (no SQL con la referencia incrustada) y pasa por la
        # guardia de entorno de A-21 como cualquier otra operacion.
        if self._ref_guard is not None and isinstance(table, str):
            self._ref_guard(table)

        with perf.span(perf.CAT_BIGQUERY, "delete_table", kind="api"):
            self._count_api_call()
            return self._client.delete_table(table, *args, **kwargs)

    def query(self, query, job_config=None, external_source: str | None = None, **kwargs):
        # `external_source`: tabla configurada que se lee fuera del entorno (ver environments.check_sql). Solo con un SELECT de una sentencia.
        if external_source is not None and not is_strict_single_select(query):
            raise ValueError("Una tabla externa solo admite una lectura.")

        if self._sql_guard is not None:
            self._sql_guard(query) if external_source is None else self._sql_guard(query, external_source)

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

        # Fuera: trabajos con `job_id` propio (protocolo de idempotencia: cortarlos cambiaria lo que su id demuestra) y SELECT que escriben en una tabla destino.
        if (limits.bq_read_job_timeout_seconds and config.job_timeout_ms is None and kind == "read" and not kwargs.get("job_id")
                and config.destination is None and is_strict_single_select(query)):
            config.job_timeout_ms = limits.bq_read_job_timeout_seconds * 1000

        for key, value in self._base_labels.items():
            labels.setdefault(key, value)

        labels.setdefault("app", APP_LABEL)
        labels["operation"] = safe_label_value(operation) or "unknown"
        labels[PROTOCOL_LABEL] = PROTOCOL_VALUE
        config.labels = labels

        try:
            entry = self._timing_start(query, config, operation, kind)
        except Exception:
            entry = None

        if self._use_single_trip(query, kind, kwargs):
            return GovernedSingleTripJob(self._client, query, config, kwargs, operation, entry, self)

        submit_start = time.perf_counter()

        try:
            job = self._client.query(query, job_config=config, **kwargs)
        except BaseException:
            self._timing_submitted(entry, submit_start, ok=False)
            raise

        self._timing_submitted(entry, submit_start, ok=True)

        return GovernedJob(job, operation, entry)

    def _use_single_trip(self, query, kind: str, kwargs: dict) -> bool:
        """PERF-2: solo con la bandera encendida, lectura, UNA sentencia SELECT/WITH...SELECT inequivoca, argumentos
        equivalentes y un cliente que expone `query_and_wait`. Todo lo demas sigue por el camino actual."""

        return (
            self._single_round_trip_reads
            and kind == "read"
            and not (set(kwargs) - _SINGLE_TRIP_KWARGS)
            and is_strict_single_select(query)
            and callable(getattr(self._client, "query_and_wait", None))
        )

    def _timing_start(self, query, config, operation, kind) -> dict | None:
        """PERF-1: registra la consulta (nombre logico + huellas del SQL; nunca el SQL ni los valores)."""

        timing = perf.current()

        if timing is None:
            return None

        try:
            shape, exact = perf.sql_digest(query, getattr(config, "query_parameters", None))
        except Exception:
            shape = exact = "-"

        timing.bump("bq_queries")
        timing.count_exact(exact)

        entry = {
            "category": perf.CAT_BIGQUERY,
            "name": safe_label_value(operation) or "unknown",
            "kind": kind,
            "target": "metadata" if self._metadata_mark in query else "data",
            "shape": shape,
            "exact": exact,
            "submit_ms": 0.0,
            "ok": True,
        }
        timing.add_operation(entry)

        return entry

    @staticmethod
    def _timing_submitted(entry, submit_start: float, ok: bool) -> None:
        try:
            GovernedClient._timing_submitted_unsafe(entry, submit_start, ok)
        except Exception:
            pass

    @staticmethod
    def _timing_submitted_unsafe(entry, submit_start: float, ok: bool) -> None:
        timing = perf.current()

        if timing is None or entry is None:
            return

        now = time.perf_counter()
        timing.add_interval(perf.CAT_BIGQUERY, submit_start, now)
        entry["submit_ms"] = round((now - submit_start) * 1000.0, 1)
        entry["duration_ms"] = entry["submit_ms"]

        if not ok:
            entry["ok"] = False
            entry["waited"] = True
            timing.bump("bq_errors")

    def __getattr__(self, name):
        return getattr(self._client, name)
