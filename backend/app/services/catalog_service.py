import copy
import json
import logging
import random
import threading
import re
import time
import unicodedata
import uuid

from fastapi import HTTPException

from google.api_core.exceptions import BadRequest, Conflict, GoogleAPICallError, NotFound
from google.cloud import bigquery

from app.config import settings
from app.services import actual_view, calculated_fields, calculated_view, catalog_identity, catalog_type, catalog_vigencia, field_structure, image_integrity, image_operations, keyed_audit, objective_rules, temporal_sql, temporal_versions
from app.services.catalog_dataset_service import catalog_dataset_service
from app.services import required_enforcement, required_observation
from app.services import reference_guard
from app.services import reference_read, reference_view
from app.services.bigquery_service import bigquery_service
from app.services.catalog_folders import catalog_folder_service
from app.services.bq_policy import (
    MAX_DISTINCT_VALUES,
    MAX_EXPORT_CELLS,
    MAX_OFFSET,
    OP_CATALOG_IDENTITY,
    OP_COUNT,
    OP_DETAIL,
    OP_DISTINCT,
    OP_EXPORT,
    OP_FIELD_BATCH,
    OP_LIST,
    OP_RECORD_DELETE,
    OP_RECORD_INSERT,
    OP_RECORD_UPDATE,
    build_job_config,
    limits,
)
from app.services.ftp_service import UnsafeFtpFilename, safe_filename
from app.services.record_filters import FILTER_BY, build_condition, key_expression, referenced_fields, where_clause, order_clause
from app.services.field_limits import prepare_field_value
from app.services.record_filters import column as column_sql
from app.utils import parallel, perf
from app.utils.cache import cached_metadata, invalidates_metadata, invalidates_users, metadata_cache
from app.utils.sql_identifiers import (
    RETENTION_COLUMNS,
    RETENTION_DDL,
    MSG_RESERVED_FIELD,
    canonical,
    is_reserved,
    quote_column,
    sql_type,
    validate_column,
    validate_new_field_name,
)

# A-06: Catalog Manager solo opera sobre tablas que el mismo creo. La prueba de
# propiedad son dos etiquetas de la tabla en BigQuery (la fila de `catalogos` no
# basta: un ADMIN podria apuntarla a una tabla ajena).
# Columnas que Catalog Manager agrega a toda tabla de catalogo, ademas de registro_id y los campos (ver create_physical_table).
INTERNAL_COLUMNS = ("fecha_creacion", "fecha_actualizacion", "creado_por", "actualizado_por")

# Actor de `creado_por` / `actualizado_por`. Un usuario autenticado se persiste SIEMPRE con su `usuario_id` (el mismo identificador de la auditoria), tomado de `current_user` en la ruta,
# nunca del cuerpo de la peticion. `SYSTEM_ACTOR` es solo para procesos realmente automaticos y se pasa de forma EXPLICITA: ningun servicio lo asume por defecto (antes, olvidar
# el actor degradaba en silencio a "sistema").
SYSTEM_ACTOR = "sistema"


def require_actor(user) -> str:
    """El actor de una escritura: un `usuario_id` o `SYSTEM_ACTOR`. Vacio o de otro tipo es un error de programacion (ValueError), no un 'sistema' silencioso."""

    if not isinstance(user, str) or not user.strip():
        raise ValueError("Una escritura requiere su actor: el usuario_id del usuario autenticado o SYSTEM_ACTOR")

    return user

# Nombres con los que BigQuery informa el tipo de una columna (estandar y heredado) -> el tipo SQL que usa esta aplicacion.
_BQ_TYPE_ALIASES = {"INTEGER": "INT64", "BOOLEAN": "BOOL", "FLOAT": "FLOAT64", "BIGNUMERIC": "BIGNUMERIC"}

MSG_TYPE_LOCKED = "El tipo de dato no puede modificarse después de crear la tabla física."
MSG_TYPE_CLASH = "La tabla física ya tiene una columna con ese nombre y otro tipo de dato. Usa el mismo tipo de la columna o elige otro nombre."

MANAGED_BY_LABEL = "managed_by"
MANAGED_BY_VALUE = "catalog-manager"
CATALOG_ID_LABEL = "catalogo_id"

MSG_TABLE_NOT_MANAGED = "La tabla no está administrada por Catalog Manager"

_LABEL_VALUE_RE = re.compile(r"[a-z0-9_-]{1,63}")

# A-28: estado de la eliminacion definitiva (columna `borrado_estado` de `catalogos`; NULL = solo solicitada).
DELETE_STATE_DELETING = "DELETING"             # aprobada y en curso: bloquea reactivar / rechazar
DELETE_STATE_TABLE_DELETED = "TABLE_DELETED"   # la fase fisica ya se confirmo: es la EVIDENCIA para reintentar
DELETE_IN_PROGRESS = (DELETE_STATE_DELETING, DELETE_STATE_TABLE_DELETED)

MSG_DELETE_IN_PROGRESS = "El catalogo tiene una eliminacion definitiva en curso"
MSG_TABLE_MISSING = (
    "La tabla fisica de este catalogo ya no existe y no hay constancia de una eliminacion previa. "
    "Revisa el catalogo y, si es correcto continuar solo con la metadata, repite la aprobacion confirmando que la tabla falta"
)


def deletion_plan(delete_physical_table: bool, state: str | None, reference_keys: bool = False) -> list[str]:
    """Orden de la eliminacion definitiva (A-28). La fila principal de `catalogos` va SIEMPRE al final y la fase
    fisica ocurre antes de tocar la metadata dependiente. Si `state` ya es TABLE_DELETED, la fase fisica no se repite.
    CAT-LOOKUP (con la funcion encendida): sin referencias entrantes antes de cualquier cambio, y la tabla de control del catalogo se elimina despues de la fase fisica."""

    steps = ["resolver_catalogo", "validar_solicitud"]

    if reference_keys:
        steps += ["validar_referencias_entrantes"]

    if delete_physical_table and state != DELETE_STATE_TABLE_DELETED:
        steps += ["validar_propiedad", "marcar_eliminando", "revalidar_propiedad", "eliminar_tabla", "marcar_tabla_eliminada"]
    elif state not in DELETE_IN_PROGRESS:
        steps += ["marcar_eliminando"]

    return steps + ["eliminar_campos"] + (["eliminar_control_referencia"] if reference_keys else []) + ["eliminar_catalogo"]


class TableFetches:
    """PERF-3: lecturas de tabla fisica (`get_table`) de UNA sola peticion. Varias comprobaciones previas de la misma peticion (propiedad de la tabla, columnas requeridas)
    comparten UN viaje a BigQuery en vez de repetirlo; si dos hilos piden la misma tabla a la vez, el segundo espera al primero. No es una cache entre peticiones: vive lo que dura
    la lectura de registros que la crea, asi que no puede mostrar un estado mas viejo que esa misma peticion. Un error al leer no se guarda (el siguiente intento vuelve a leer)."""

    def __init__(self, fetch, known: dict | None = None):
        """`known`: tablas que ESTA misma peticion ya leyo (p. ej. las del plan de referencias)."""

        self._fetch = fetch
        self._lock = threading.Lock()
        self._tables: dict = dict(known or {})

    def get(self, table_ref: str):
        with self._lock:
            if table_ref in self._tables:
                return self._tables[table_ref]

            table = self._fetch(table_ref)
            self._tables[table_ref] = table

            return table

    def peek(self, table_ref: str):
        """La tabla ya leida en ESTA peticion, o None si aun no se leyo (nunca hace una lectura nueva)."""

        with self._lock:
            return self._tables.get(table_ref)


class ExportTooLarge(HTTPException):
    """La exportacion supera el maximo de filas permitido (400)."""

    def __init__(self, max_rows: int):
        super().__init__(
            status_code=400,
            detail=(
                f"La exportacion supera el maximo de {max_rows} registros: "
                "aplica filtros o elige menos columnas"
            ),
        )


class UnmanagedTableError(HTTPException):
    """La tabla existe pero no es de este catalogo (409, mensaje generico)."""

    def __init__(self):
        super().__init__(status_code=409, detail=MSG_TABLE_NOT_MANAGED)


class TableMissingError(HTTPException):
    """Falta la tabla fisica y no hay evidencia de una eliminacion previa (409): no se oculta."""

    def __init__(self):
        super().__init__(status_code=409, detail=MSG_TABLE_MISSING)


class DeleteInProgressError(HTTPException):
    def __init__(self):
        super().__init__(status_code=409, detail=MSG_DELETE_IN_PROGRESS)


# --- Campos calculados (fase 2: metadata y CRUD de campos; el motor de formulas vive en calculated_fields.py) ---

# Serializacion de las altas de campos: TODA transaccion que inserta en `catalogos_campos` empieza con un UPDATE de la fila de control del catalogo. Contrato: docs/catalog-field-batch-and-reorder.md
FIELD_CONTROL_TABLE = "catalog_field_structure_control"
FIELD_STRUCTURE_CONFLICT_MARK = "FIELD_STRUCTURE_CONFLICT"   # mensaje del RAISE: nombre u orden ya activos (comprobado DESPUES de tomar el control)
FIELD_CONTROL_MISSING_MARK = "FIELD_CONTROL_MISSING"         # el UPDATE de control no afecto exactamente una fila: el catalogo no tiene fila de control
FIELD_BATCH_ROWS_MARK = "FIELD_BATCH_ROWS"                   # el INSERT no inserto el numero esperado de filas
FIELD_ORDER_TAKEN_MARK = "FIELD_ORDER_TAKEN"                 # PUT de un campo: el nuevo `orden` ya es de OTRO campo activo (comprobado DESPUES de tomar el control)
FIELD_PUT_MISSING_MARK = "FIELD_PUT_MISSING"                 # PUT de un campo: el UPDATE no afecto exactamente una fila (el campo no existe en este catalogo)
FIELD_ORDER_CONFLICT_MARK = "FIELD_ORDER_CONFLICT"           # el UPDATE del reorden no afecto lo esperado: `expected` ya no coincide con el estado actual
MAX_FIELD_DESCRIPTION = 300         # caracteres de la descripcion funcional de un campo
MAX_CALCULATED_FIELDS = 20          # por catalogo; el limite de UNA formula es del motor, este es del catalogo
MSG_CALCULATED_DISABLED = "Los campos calculados no estan habilitados."
MSG_CALCULATED_CONVERSION = (
    "Un campo no puede convertirse de normal a calculado ni de calculado a normal: cree un campo nuevo."
)
UNSET = object()                    # "no viene en la peticion" (distinto de null)


class CalculatedFieldRejection(HTTPException):
    """Rechazo propio de los campos calculados (formula invalida, dependencias, conversion...). Las rutas lo registran en la auditoria como REJECTED."""

    def __init__(self, status_code: int, detail: str, code: str = "calculated_field_rejected"):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


MSG_CALCULATED_FIELDS_OFF = (
    "Este catalogo contiene campos calculados, pero la funcionalidad esta deshabilitada. "
    "Vuelva a habilitar CALCULATED_FIELDS_ENABLED para acceder al catalogo o administrar y eliminar sus campos calculados."
)
MSG_VIEW_STALE = (
    "La vista de campos calculados de este catalogo no existe o esta desactualizada: ejecute 'Actualizar tabla' (create-table) para regenerarla."
)


class CalculatedFieldNotImportable(HTTPException):
    """Un archivo de importacion trae una columna calculada, o un campo calculado se usa como clave de duplicados (400, codigo estable)."""

    def __init__(self, detail: str):
        super().__init__(status_code=400, detail=detail)
        self.code = "calculated_field_not_importable"


class CalculatedFieldsDisabledError(HTTPException):
    """El catalogo tiene campos calculados pero la bandera esta apagada: se bloquea (409) en vez de tratarlos como campos normales."""

    def __init__(self):
        super().__init__(status_code=409, detail=MSG_CALCULATED_FIELDS_OFF)
        self.code = "calculated_fields_disabled"


class CalculatedViewStaleError(HTTPException):
    """La vista `__calc` no existe o no corresponde a la metadata actual (409): no se sirven valores calculados con una formula vieja."""

    def __init__(self):
        super().__init__(status_code=409, detail=MSG_VIEW_STALE)
        self.code = "calculated_view_stale"


class CatalogIntegrityRejection(HTTPException):
    """Rechazo de dominio de la integridad del catalogo: configuracion de imagenes invalida o tabla fisica desactualizada. Lleva un codigo estable (`code`) para la
    auditoria y el frontend; el mensaje es para el usuario (sin SQL ni detalles internos)."""

    def __init__(self, status_code: int, detail: str, code: str):
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


class ObjectiveRejection(CatalogIntegrityRejection):
    """Rechazo de la integridad de un catalogo de OBJETIVOS (Paso C). Es un `CatalogIntegrityRejection` (las rutas ya lo auditan con su `code`) pero su `detail` es estable:
    `{code, message, ...}` (required_type, missing_types, campo_id). Nunca se usa para un conflicto de infraestructura (FIELD_STRUCTURE_CONFLICT)."""

    def __init__(self, problem: "objective_rules.ObjectiveProblem"):
        super().__init__(problem.status, problem.detail, problem.code)


MSG_SELF_APPROVAL = "Quien solicitó la eliminación no puede aprobarla. Otro SUPER_ADMIN debe aprobar esta solicitud."
MSG_REQUEST_ALREADY_PENDING = "Este catálogo ya tiene una solicitud de eliminación pendiente. Recházala antes de crear una nueva."

MSG_TABLE_OUT_OF_SYNC = "La tabla física del catálogo está desactualizada. Actualiza la tabla antes de guardar registros."
MSG_TABLE_CHANGED_MEANWHILE = "La tabla física del catálogo cambió mientras tanto. Recarga la página para ver el estado actual."
MSG_TABLE_OUT_OF_SYNC_READ ="La tabla física del catálogo está desactualizada. Actualiza la tabla antes de consultar esos datos."

# Errores de esquema de BigQuery inequivocos (columna inexistente). Solo estos se traducen a 409 en una lectura: cualquier otro BadRequest sigue siendo un fallo real.
_MISSING_COLUMN_ERROR = re.compile(r"unrecognized name|not found inside|name \S+ not found|field name \S+ does not exist", re.IGNORECASE)


def table_out_of_sync(missing: list[str], reading: bool = False) -> CatalogIntegrityRejection:
    """409: hay campos activos de la definicion sin columna fisica (BigQuery rechazaria la operacion y el usuario veria un 500). `reading` ajusta el texto para una
    lectura (consulta, filtro, valores distintos, exportacion); el codigo y el estado son los mismos."""

    message = MSG_TABLE_OUT_OF_SYNC_READ if reading else MSG_TABLE_OUT_OF_SYNC

    if missing:
        message = f"{message} Faltan las columnas: {', '.join(missing)}."

    return CatalogIntegrityRejection(409, message, "table_out_of_sync")


def calculated_fields_enabled() -> bool:
    return bool(settings.calculated_fields_enabled)


def is_calculated(field: dict) -> bool:
    """Un campo es calculado si su metadata `calculado` (derivada de `calculo`) es verdadera. Con la bandera apagada la metadata no se lee y ninguno lo es."""

    return bool(field.get("calculado"))


def ownership_labels(catalog_id: str) -> dict:
    """Etiquetas que se ponen a una tabla nueva. BigQuery solo admite minusculas,
    digitos, '_' y '-' (max. 63); los catalogo_id son uuid4, que lo cumplen."""

    value = str(catalog_id).strip().lower()

    if not _LABEL_VALUE_RE.fullmatch(value):
        raise HTTPException(
            status_code=400,
            detail="El identificador del catalogo no es valido para etiquetar la tabla",
        )

    return {MANAGED_BY_LABEL: MANAGED_BY_VALUE, CATALOG_ID_LABEL: value}


ALLOWED_FIELD_TYPES = {
    "STRING",
    "INT64",
    "NUMERIC",
    "BOOL",
    "DATE",
    "DATETIME",
    "TIMESTAMP",
    "IMAGEN",
}


def clean_image_value(field_name: str, value):
    """Valor permitido para un campo IMAGEN: null (o vacio) o un nombre de archivo
    valido segun ftp_service.safe_filename. Cualquier otra cosa (rutas, '..',
    separadores, extensiones no permitidas, tipos que no son texto) -> 400."""

    if value is None or value == "":
        return None

    try:
        return safe_filename(value)
    except UnsafeFtpFilename:
        raise HTTPException(
            status_code=400,
            detail=f"Nombre de archivo no permitido en el campo {field_name}",
        )


MSG_RECORD_CREATED = "Registro creado correctamente"


class CatalogService:

    def validate_identifier(self, value: str) -> str:
        # A-29: un componente de proyecto / dataset / tabla / columna existente; la regla vive en utils/sql_identifiers.py.
        return validate_column(value)

    @cached_metadata
    def get_organization(self, organization_id: str):
        query = f"""
        SELECT
            organizacion_id,
            nombre,
            codigo,
            proyecto_bigquery,
            dataset_catalogos,
            ruta_ftp_base,
            url_publica_base
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones`
        WHERE organizacion_id = @organization_id
          AND activo = TRUE
        LIMIT 1
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "organization_id",
                    "STRING",
                    organization_id,
                )
            ]
        )

        rows = bigquery_service.client.query(
            query,
            job_config=job_config,
        ).result()

        result = [dict(row.items()) for row in rows]

        if not result:
            raise HTTPException(
                status_code=404,
                detail="Organizacion no encontrada",
            )

        return result[0]

    @staticmethod
    def _requester_sql(base: str) -> tuple[str, str]:
        """(JOIN, expresion) para MOSTRAR quien solicito un borrado. `borrado_solicitado_por` persiste el `usuario_id` (la identidad canonica, la misma de la auditoria); la UI recibe el
        email ya resuelto bajo la MISMA clave. Si no hay usuario que coincida (email historico, usuario desconocido) se devuelve el valor almacenado, sin alterarlo."""

        return (
            f"LEFT JOIN `{base}.usuarios` u ON u.usuario_id = c.borrado_solicitado_por",
            "COALESCE(u.email, c.borrado_solicitado_por)",
        )

    @cached_metadata
    def get_catalogs(self, organization_id: str, activo: bool = True):
        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        requester_join, requester = self._requester_sql(base)

        query = f"""
        SELECT
            c.catalogo_id,
            c.organizacion_id,
            c.nombre,
            c.descripcion,
            c.proyecto_bigquery,
            c.dataset_bigquery,
            c.tabla_bigquery,
            c.permite_imagenes,
            COALESCE(c.tipo_catalogo, 'normal') AS tipo_catalogo,
            COALESCE(c.modo_vigencia, 'actual') AS modo_vigencia,
            COALESCE(SAFE_CAST(JSON_VALUE(TO_JSON_STRING(c), '$.conserva_bajas') AS BOOL), FALSE) AS conserva_bajas,
            JSON_VALUE(TO_JSON_STRING(c), '$.campo_fecha_inicio') AS campo_fecha_inicio,
            c.storage_id,
            c.ruta_imagenes,
            c.url_publica_imagenes,
            c.campo_nombre_imagen,
            c.activo,
            c.borrado_solicitado,
            {requester} AS borrado_solicitado_por,
            c.fecha_creacion,
            c.fecha_actualizacion
        FROM `{base}.catalogos` c
        {requester_join}
        WHERE c.organizacion_id = @organization_id
          AND c.activo = @activo
        ORDER BY c.nombre
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "organization_id",
                    "STRING",
                    organization_id,
                ),
                bigquery.ScalarQueryParameter(
                    "activo",
                    "BOOL",
                    activo,
                ),
            ]
        )

        rows = bigquery_service.client.query(
            query,
            job_config=job_config,
        ).result()

        return [dict(row.items()) for row in rows]

    # PERF-3: UNA sola lectura de `catalogos` (y, con campos calculados encendidos, tambien de `catalogos_campos`) alimenta `get_catalog_organization_id`, `get_catalog` y
    # `get_catalog_fields`. Antes eran 2-3 consultas seriales sobre las mismas filas (~0.5 s cada una, en frio). La fila se lee SIN filtrar por `activo` (la organizacion de un catalogo
    # inactivo se sigue resolviendo, como antes) y `get_catalog` aplica `activo = TRUE` despues, con el mismo 404. Los campos viajan CRUDOS y se interpretan en `get_catalog_fields`
    # (un error de interpretacion, p. ej. calculados deshabilitados, nunca debe romper la autorizacion). Se cachea con el mismo TTL y la misma invalidacion que el resto de la metadata.
    _CATALOG_COLUMNS = """
            c.catalogo_id,
            c.organizacion_id,
            c.nombre,
            c.descripcion,
            c.proyecto_bigquery,
            c.dataset_bigquery,
            c.tabla_bigquery,
            c.permite_imagenes,
            COALESCE(c.tipo_catalogo, 'normal') AS tipo_catalogo,
            COALESCE(c.modo_vigencia, 'actual') AS modo_vigencia,
            COALESCE(SAFE_CAST(JSON_VALUE(TO_JSON_STRING(c), '$.conserva_bajas') AS BOOL), FALSE) AS conserva_bajas,
            JSON_VALUE(TO_JSON_STRING(c), '$.campo_fecha_inicio') AS campo_fecha_inicio,
            c.storage_id,
            c.ruta_imagenes,
            c.url_publica_imagenes,
            c.campo_nombre_imagen,
            c.activo"""

    def _field_columns(self, read_calculo: bool, alias: str = "") -> str:
        # Quien use esta lista debe nombrar la tabla `cf`: `TO_JSON_STRING(<tabla>)` con el nombre de la tabla entre comillas invertidas no se reconoce como fila (BigQuery real, DEV 11/12/2026).
        prefix = f"{alias}." if alias else ""
        calculo_column = f",\n            TO_JSON_STRING({prefix}calculo) AS calculo" if read_calculo else ""

        return f"""
            {prefix}campo_id,
            {prefix}catalogo_id,
            {prefix}nombre_campo,
            {prefix}etiqueta,
            {prefix}tipo,
            {prefix}obligatorio,
            {prefix}orden,
            {prefix}activo,
            COALESCE({prefix}clave_negocio, FALSE) AS clave_negocio,
            COALESCE({prefix}versionado, FALSE) AS versionado,
            JSON_VALUE(TO_JSON_STRING(cf), '$.descripcion') AS descripcion{calculo_column}"""

    def _catalog_bundle(self, catalog_id: str) -> dict:
        """{"row": fila del catalogo (cualquier estado), "fields": filas crudas de campos activos o None}. 404 si el catalogo no existe (no se cachea)."""

        key = ("catalog_bundle", catalog_id)
        hit, value = metadata_cache.get(key)
        perf.cache_event("metadata", hit)

        if hit:
            return copy.deepcopy(value)

        # Con campos calculados encendidos la lectura de campos no necesita ninguna comprobacion previa (get_table): va en la MISMA consulta. Apagado: solo la fila (los campos
        # se leen aparte, con su comprobacion de la columna `calculo`, como siempre).
        with_fields = calculated_fields_enabled()
        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        with_clause = ""
        fields_select = ""
        fields_join = ""

        if with_fields:
            # BigQuery no admite subconsultas correlacionadas contra otra tabla: los campos se agregan en un CTE (un arreglo ordenado por `orden`) y se unen con LEFT JOIN.
            # Un catalogo sin campos activos trae `campos` NULL (se interpreta como lista vacia).
            with_clause = f"""WITH campos_activos AS (
            SELECT catalogo_id, ARRAY_AGG(STRUCT({self._field_columns(True)}) ORDER BY orden) AS campos
            FROM `{base}.catalogos_campos` cf
            WHERE catalogo_id = @catalog_id
              AND activo = TRUE
            GROUP BY catalogo_id
        )
        """
            fields_select = ",\n            f.campos AS campos"
            fields_join = "LEFT JOIN campos_activos f ON f.catalogo_id = c.catalogo_id"

        query = f"""
        {with_clause}SELECT{self._CATALOG_COLUMNS}{fields_select}
        FROM `{base}.catalogos` c
        {fields_join}
        WHERE c.catalogo_id = @catalog_id
        LIMIT 1
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("catalog_id", "STRING", catalog_id),
            ]
        )

        rows = list(bigquery_service.client.query(query, job_config=job_config).result())

        if not rows:
            raise HTTPException(
                status_code=404,
                detail="Catalogo no encontrado",
            )

        row = dict(rows[0].items())
        campos = row.pop("campos", None) if with_fields else None
        bundle = {"row": row, "fields": [dict(field) for field in (campos or [])] if with_fields else None}
        metadata_cache.set(key, copy.deepcopy(bundle))

        return bundle

    def get_catalog_organization_id(self, catalog_id: str) -> str:
        return self._catalog_bundle(catalog_id)["row"]["organizacion_id"]

    def get_catalog(self, catalog_id: str):
        row = self._catalog_bundle(catalog_id)["row"]

        if not row.get("activo"):
            raise HTTPException(
                status_code=404,
                detail="Catalogo no encontrado",
            )

        return row

    def get_catalog_row_any_status(self, catalog_id: str) -> dict:
        """Fila del catalogo en cualquier estado (activo o inactivo), de la misma lectura cacheada. 404 si no existe."""

        return self._catalog_bundle(catalog_id)["row"]

    def _bundled_field_rows(self, catalog_id: str):
        """Filas crudas de campos ya leidas junto con el catalogo (o None si no estan disponibles: se leen aparte)."""

        hit, value = metadata_cache.get(("catalog_bundle", catalog_id))

        if hit and value.get("fields") is not None:
            return copy.deepcopy(value["fields"])

        return None

    def _query_field_rows(self, catalog_id: str, read_calculo: bool) -> list[dict]:
        """Filas crudas de campos activos de un catalogo (consulta propia: la lectura de siempre)."""

        query = f"""
        SELECT{self._field_columns(read_calculo)}
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos_campos` cf
        WHERE catalogo_id = @catalog_id
          AND activo = TRUE
        ORDER BY orden
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "catalog_id",
                    "STRING",
                    catalog_id,
                )
            ]
        )

        rows = bigquery_service.client.query(
            query,
            job_config=job_config,
        ).result()

        return [dict(row.items()) for row in rows]

    @cached_metadata
    def get_catalog_fields(self, catalog_id: str):
        # `calculo` (JSON) se lee como texto con TO_JSON_STRING: no depende de como el cliente de Python represente el tipo JSON.
        # Bandera ENCENDIDA: siempre se lee. Bandera APAGADA: solo si el esquema ya tiene la columna (se comprueba y se cachea) para poder detectar campos calculados y NO
        # tratarlos como normales; un esquema sin migrar (produccion hoy) mantiene la consulta de siempre, que no menciona `calculo`.
        calculated = calculated_fields_enabled()
        bundled = self._bundled_field_rows(catalog_id) if calculated else None

        if bundled is not None:
            # PERF-3: ya se leyeron junto con el catalogo (misma consulta): no se vuelve a consultar BigQuery.
            read_calculo = True
            fields = bundled
        else:
            read_calculo = calculated or self._has_calculo_column()
            fields = self._query_field_rows(catalog_id, read_calculo)

        for field in fields:
            # Descripcion funcional (opcional; la columna puede no existir aun): ausente cuando no hay texto.
            if field.get("descripcion") is None:
                field.pop("descripcion", None)

        if read_calculo:
            for field in fields:
                # TO_JSON_STRING(NULL) devuelve el texto "null": ambos significan campo normal.
                raw = field.get("calculo")
                field["calculo"] = json.loads(raw) if isinstance(raw, str) and raw else None
                field["calculado"] = isinstance(field["calculo"], dict)

            if not calculated:
                # Bandera apagada: un campo calculado NO se trata como normal (se le escribiria o filtraria como si tuviera columna fisica). El catalogo se bloquea con 409
                # hasta habilitar la funcion o eliminar esos campos; la metadata no se borra ni se convierte. Sin calculados, las filas son las de siempre.
                if any(field["calculado"] for field in fields):
                    raise CalculatedFieldsDisabledError()

                for field in fields:
                    del field["calculo"], field["calculado"]

        return fields

    def _has_calculo_column(self) -> bool:
        """True si `catalogos_campos` ya tiene la columna `calculo` (esquema migrado). Se cachea con el resto de la metadata."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        key = ("calculo_column", base)
        hit, value = metadata_cache.get(key)

        if hit:
            return value

        table = bigquery_service.client.get_table(f"{base}.catalogos_campos")
        value = any(column.name == "calculo" for column in table.schema)
        metadata_cache.set(key, value)

        return value

    # --- Propiedad de las tablas fisicas (A-06) ----------------------------

    def _table_ref(self, catalog: dict) -> str:
        project = self.validate_identifier(catalog["proyecto_bigquery"])
        dataset = self.validate_identifier(catalog["dataset_bigquery"])
        table = self.validate_identifier(catalog["tabla_bigquery"])

        return f"{project}.{dataset}.{table}"

    def _fetch_table(self, table_ref: str):
        """Tabla de BigQuery o None si no existe."""

        try:
            return bigquery_service.client.get_table(table_ref)
        except NotFound:
            return None

    @staticmethod
    def _is_managed(bq_table, catalog: dict) -> bool:
        labels = getattr(bq_table, "labels", None) or {}

        return (
            labels.get(MANAGED_BY_LABEL) == MANAGED_BY_VALUE
            and labels.get(CATALOG_ID_LABEL) == str(catalog["catalogo_id"]).strip().lower()
        )

    def assert_managed_table(self, catalog: dict, fresh: bool = False, fetches=None):
        """Punto unico de control: la tabla fisica del catalogo debe existir y
        llevar managed_by=catalog-manager Y catalogo_id igual al del catalogo.

        - No existe -> 404 (aun no se crea).
        - Existe sin etiquetas, o de otro catalogo -> 409 generico y NO se opera.
        - `fresh=True` consulta BigQuery siempre (operaciones destructivas); si no,
          un resultado positivo se reutiliza hasta 30 s (el cache de metadatos se
          vacia con cualquier escritura).
        - `fetches` (PERF-3, opcional): lecturas de tabla de UNA peticion (`TableFetches`); varias comprobaciones de la misma peticion comparten UN `get_table` en vez de repetirlo.
          Solo se pasa en lecturas de registros; las operaciones destructivas no lo usan.
        Se llama justo antes de cada SELECT/INSERT/UPDATE/DELETE/ALTER/DROP sobre
        la tabla de un catalogo, nunca despues.
        """

        table_ref = self._table_ref(catalog)
        key = (
            "managed_table",
            table_ref,
            str(catalog["catalogo_id"]).strip().lower(),
        )

        if not fresh:
            hit, _ = metadata_cache.get(key)

            if hit:
                return None

        bq_table = fetches.get(table_ref) if fetches is not None else self._fetch_table(table_ref)

        if bq_table is None:
            raise HTTPException(
                status_code=404,
                detail="La tabla fisica de este catalogo aun no ha sido creada",
            )

        if not self._is_managed(bq_table, catalog):
            raise UnmanagedTableError()

        metadata_cache.set(key, True)

        return bq_table

    @staticmethod
    def _missing_columns(physical: dict, names) -> list[str]:
        """Nombres (tal como se pidieron, sin repetir) que la tabla fisica no tiene. Unica comparacion de columnas: la usan `table_sync_status` y el preflight de escritura.
        Una columna fisica de mas (huerfana) no cuenta: solo importa lo que se va a escribir."""

        return list(dict.fromkeys(name for name in names if str(name).upper() not in physical))

    def assert_physical_columns(self, catalog: dict, columns, reading: bool = False, fetches=None) -> None:
        """Preflight: las columnas que se van a escribir (o a referenciar en una lectura) deben existir en la tabla fisica. Si falta alguna: 409 `table_out_of_sync` ANTES de
        ejecutar la consulta (si no, BigQuery la rechaza y el usuario ve un 500). Ademas comprueba la propiedad de la tabla (como assert_managed_table): sin tabla, 404.
        Un resultado positivo se reutiliza hasta 30 s (el cache de metadatos se vacia con 'Actualizar tabla' y con cualquier cambio de campos). `reading` solo cambia el
        texto del 409."""

        wanted = tuple(dict.fromkeys(str(name) for name in columns))
        key = ("physical_columns", self._table_ref(catalog), str(catalog["catalogo_id"]).strip().lower(), tuple(sorted(name.upper() for name in wanted)))
        hit, _ = metadata_cache.get(key)

        if hit:
            return

        bq_table = self.assert_managed_table(catalog, fresh=True, fetches=fetches) if fetches is not None else self.assert_managed_table(catalog, fresh=True)
        missing = self._missing_columns(self._physical_types(bq_table), wanted)

        if missing:
            raise table_out_of_sync(missing, reading=reading)

        metadata_cache.set(key, True)

    def _assert_readable(self, catalog: dict, fields=(), internal=(), fetches=None) -> None:
        """Preflight de LECTURA por columnas requeridas: la tabla debe existir (404) y tener las columnas fisicas de los `fields` que la consulta referencia (busqueda, filtros,
        valores distintos, columnas exportadas) y las `internal` que usa (p. ej. el ORDER BY). Un campo calculado no tiene columna fisica (su valor sale de la vista `__calc`):
        no se exige. Un `SELECT *` sin referencias dinamicas no pide nada mas que sus columnas internas: un catalogo con campos pendientes de sincronizar sigue listando."""

        names = [field["nombre_campo"] for field in fields if not is_calculated(field)]
        names.extend(internal)

        if not names:
            self.assert_managed_table(catalog) if fetches is None else self.assert_managed_table(catalog, fetches=fetches)
            return

        self.assert_physical_columns(catalog, names, reading=True) if fetches is None else self.assert_physical_columns(catalog, names, reading=True, fetches=fetches)

    def assert_table_name_free(self, project: str, dataset: str, table: str) -> None:
        """Un catalogo nuevo no puede adoptar una tabla que ya existe."""

        if self._fetch_table(f"{project}.{dataset}.{table}") is not None:
            raise HTTPException(
                status_code=409,
                detail="Ya existe una tabla con ese nombre en el dataset de la organizacion",
            )

    def table_snapshot(self, catalog: dict) -> dict:
        """Estado de la tabla fisica SOLO con su metadata (sin ningun job de consulta): `state` = ready | missing | foreign | unknown, y para `ready` el `num_rows` y la fecha de la
        ultima modificacion. Nunca lanza: lo que no se puede leer es `unknown`."""

        try:
            table = self._fetch_table(self._table_ref(catalog))
        except Exception:
            logging.getLogger(__name__).warning("table_snapshot_failed catalog_id=%s", catalog.get("catalogo_id"), exc_info=True)

            return {"state": "unknown"}

        if table is None:
            return {"state": "missing"}

        if not self._is_managed(table, catalog):
            return {"state": "foreign"}

        rows = getattr(table, "num_rows", None)

        return {"state": "ready", "num_rows": rows if isinstance(rows, int) else None, "modified": getattr(table, "modified", None)}

    def catalogs_ready_for_capture(self, catalogs: list[dict]) -> set[str]:
        """Ids de los catalogos (filas de `get_catalogs`) cuya tabla existe y es suya: la misma compuerta que aplica cada alta. Solo lee metadata de tablas; ante cualquier error el catalogo no se ofrece."""

        def ready(catalog: dict):
            try:
                self.assert_managed_table(catalog)
            except HTTPException:
                return None
            except Exception:
                logging.getLogger(__name__).warning("capture_table_check_failed catalog_id=%s", catalog.get("catalogo_id"), exc_info=True)
                return None

            return catalog.get("catalogo_id")

        checks = [deferred.get() for deferred in [parallel.submit(ready, catalog) for catalog in catalogs]]

        return {catalog_id for catalog_id in checks if catalog_id}

    @cached_metadata
    def table_exists(self, catalog_id: str) -> bool:
        """True si la tabla existe y es de este catalogo; False si no existe;
        409 si existe pero no esta administrada por Catalog Manager. Tambien es
        la compuerta de la importacion de registros."""

        catalog = self.get_catalog(catalog_id)

        bq_table = self._fetch_table(self._table_ref(catalog))

        if bq_table is None:
            return False

        if not self._is_managed(bq_table, catalog):
            raise UnmanagedTableError()

        return True

    def table_sync_status(self, catalog_id: str) -> dict:
        """Estado REAL de la tabla fisica frente a la definicion actual de campos (siempre consulta BigQuery; sin cache).

        - exists:          la tabla existe y es de este catalogo (si existe sin ser suya: 409, como en table_exists)
        - missing_columns: columnas de la definicion actual (campos activos + columnas internas) que la tabla fisica aun no tiene.
                           Es exactamente lo que `create_physical_table` agrega con ALTER (solo agrega columnas), asi que
                           "Actualizar tabla" lo resuelve.
        - type_mismatches: campos cuya columna fisica existe con OTRO tipo que el de la definicion (`expected` = tipo SQL de la
                           definicion, `actual` = tipo en BigQuery). "Actualizar tabla" NO puede resolverlo (solo agrega columnas);
                           se corrige devolviendo el campo a un tipo compatible con la columna (ver update_catalog_field).
        - physical_fields: campos activos que ya tienen columna fisica: su tipo ya no se puede cambiar.
        - pending:         hay algo por resolver: la tabla no existe y hay campos configurados, faltan columnas o hay tipos que no
                           coinciden. Un catalogo sin campos y sin tabla NO esta pendiente (no hay nada que crear).
        - synchronized:    la tabla existe, no le falta ninguna columna y los tipos coinciden.

        Etiqueta, orden y obligatoriedad son metadata LOGICA: no forman parte de la estructura fisica (las columnas se crean
        siempre nullable; la obligatoriedad se valida en la aplicacion), asi que cambiarlas no deja la tabla pendiente.
        Funciona para catalogos activos e inactivos."""

        # PERF-3: la fila del catalogo sale de la misma lectura (cacheada, cualquier estado) que la autorizacion y los campos; 404 si no existe. Lo que SIEMPRE se consulta a BigQuery
        # en cada llamada sigue siendo el estado real de la tabla fisica y de las vistas.
        catalog = self.get_catalog_row_any_status(catalog_id)

        # Los campos calculados no tienen columna fisica: no cuentan para la sincronizacion de la tabla (si para la de la vista).
        all_fields = self.get_catalog_fields(catalog_id)
        fields = [field for field in all_fields if not is_calculated(field)]

        # PERF-3: la tabla fisica y las vistas son lecturas INDEPENDIENTES (solo dependen del catalogo): se piden a la vez. Las vistas son especulativas: si la tabla ni existe o es ajena
        # se descartan (antes ni se leian en ese caso) y su error no cambia la respuesta; si se usan, un error se relanza en el mismo punto que antes.
        view = parallel.submit(self._fetch_table, self._view_ref(catalog)) if calculated_fields_enabled() else None
        actual = parallel.submit(self._fetch_table, self._actual_ref(catalog)) if catalog_vigencia.is_historic(catalog) else None

        try:
            return self._sync_status(catalog, all_fields, fields, view.get if view is not None else None, actual.get if actual is not None else None)
        finally:
            for pending_read in (view, actual):
                if pending_read is not None:
                    pending_read.wait()          # ninguna lectura lanzada sobrevive a la peticion

    def _sync_status(self, catalog: dict, all_fields: list[dict], fields: list[dict], view_fetch, actual_fetch) -> dict:
        bq_table = self._fetch_table(self._table_ref(catalog))

        if bq_table is None:
            return self._with_view_status({
                "exists": False,
                "synchronized": False,
                "pending": bool(fields),
                "missing_columns": [],
                "type_mismatches": [],
                "physical_fields": [],
            }, catalog, all_fields, None, view_fetch=view_fetch)

        if not self._is_managed(bq_table, catalog):
            raise UnmanagedTableError()

        physical = self._physical_types(bq_table)
        technical = temporal_versions.TECHNICAL_COLUMNS if catalog_vigencia.is_historic(catalog) else (RETENTION_COLUMNS if catalog.get("conserva_bajas") else ())
        expected = ["registro_id", *technical, *[field["nombre_campo"] for field in fields], *INTERNAL_COLUMNS]
        missing = self._missing_columns(physical, expected)

        mismatches = []
        physical_fields = []

        for field in fields:
            actual = physical.get(field["nombre_campo"].upper())

            if actual is None:
                continue

            physical_fields.append(field["nombre_campo"])
            wanted = sql_type(field["tipo"])

            if actual != wanted:
                mismatches.append({"field": field["nombre_campo"], "expected": wanted, "actual": actual})

        pending = bool(missing or mismatches)

        return self._with_view_status({
            "exists": True,
            "synchronized": not pending,
            "pending": pending,
            "missing_columns": missing,
            "type_mismatches": mismatches,
            "physical_fields": physical_fields,
        }, catalog, all_fields, bq_table, view_fetch=view_fetch, actual_fetch=actual_fetch)

    def _with_view_status(self, status: dict, catalog: dict, fields: list[dict], bq_table, view_fetch=None, actual_fetch=None) -> dict:
        """Con la funcion encendida suma el estado de la vista `__calc` (view_required / view_exists / view_synced / view_pending); una vista pendiente deja la tabla
        'pendiente' (se resuelve con 'Actualizar tabla'). Apagada: el contrato es el de siempre.
        `view_fetch` / `actual_fetch` (PERF-3, opcionales): lectura de la vista ya lanzada (en paralelo con la de la tabla); sin ellas cada vista se lee aqui, como antes."""

        if calculated_fields_enabled():
            view = self.view_status(catalog, fields, bq_table, **({"fetch_view": view_fetch} if view_fetch is not None else {}))
            status.update(view)

            if view["view_pending"]:
                status["pending"] = True
                status["synchronized"] = False

        # Campos REFERENCIA (CAT-LOOKUP): estado de `__ref`, solo si el catalogo la necesita o la conserva; una vista pendiente deja la tabla 'pendiente'.
        if reference_read.has_reference_fields(catalog["catalogo_id"]):
            reference = self.reference_view_status(catalog, fields, bq_table)

            if reference["reference_view_required"] or reference["reference_view_exists"]:
                status.update(reference)

                if reference["reference_view_pending"]:
                    status["pending"] = True
                    status["synchronized"] = False

        # Catalogo historico: tambien la vista `__actual` (con tabla fisica): una vista pendiente deja la tabla 'pendiente'.
        if bq_table is not None and catalog_vigencia.is_historic(catalog):
            actual = self.actual_view_status(catalog, fields, bq_table, **({"fetch_view": actual_fetch} if actual_fetch is not None else {}))
            status.update(actual)

            if actual["actual_view_pending"]:
                status["pending"] = True
                status["synchronized"] = False

        return status

    @staticmethod
    def _physical_types(bq_table) -> dict[str, str]:
        """{NOMBRE_EN_MAYUSCULAS: tipo SQL normalizado} de las columnas fisicas."""

        return {
            schema_field.name.upper(): _BQ_TYPE_ALIASES.get(str(schema_field.field_type).upper(), str(schema_field.field_type).upper())
            for schema_field in bq_table.schema
        }

    @invalidates_metadata
    def create_physical_table(self, catalog_id: str):
        """Crea o amplia la tabla fisica y, con la funcion de campos calculados encendida, sincroniza despues la vista `__calc` (crearla, regenerarla o eliminarla).
        Apagada: solo la tabla, como siempre."""

        result = self._create_or_update_table(catalog_id)

        if calculated_fields_enabled():
            result["view"] = self.sync_calculated_view(catalog_id)

        # Campos REFERENCIA: `<tabla>__ref`, sobre `__calc` si existe. Idempotente (firma).
        if reference_read.has_reference_fields(catalog_id):
            result["reference_view"] = self.sync_reference_view(catalog_id)

        # Catalogo HISTORICO: `<tabla>__actual` (versiones en vigor hoy), sobre `__calc` si existe. Idempotente (firma).
        if catalog_vigencia.is_historic(self.get_catalog(catalog_id)):
            result["actual_view"] = self.sync_actual_view(catalog_id)

        return result

    def _create_or_update_table(self, catalog_id: str):
        catalog = self.get_catalog(catalog_id)
        objective = objective_rules.applies(catalog)
        # Objetivos: los campos que deciden el esquema se leen sin cache (la decision de materializar la tabla no puede basarse en una lectura de hasta 30 s).
        fields = self._fields_fresh(catalog_id) if objective else self.get_catalog_fields(catalog_id)

        historic = catalog_vigencia.is_historic(catalog)

        # Catalogo HISTORICO: la configuracion (clave de negocio, campos versionados) debe ser valida ANTES de crear la tabla; despues es inmutable (H13).
        if historic:
            catalog_vigencia.validate_configuration(fields)

        # Misma validacion que protege eliminar/desactivar campos: un catalogo ya inconsistente se informa con un error claro (nunca se repara solo).
        image_problem = image_integrity.validate_image_configuration(catalog, fields)

        if image_problem is not None:
            raise CatalogIntegrityRejection(400, image_problem.message, image_problem.code)

        # Objetivos (D3): el catalogo puede existir incompleto, pero NO se crea ni se actualiza su tabla fisica hasta cumplir >= 1 STRING, DATE y NUMERIC normales y activos. Se valida ANTES de
        # cualquier DDL. No toma el control estructural: un DDL no puede ir dentro de una transaccion de BigQuery y, una vez cumplido, ninguna operacion protegida puede volver a incumplirlo.
        if objective:
            readiness = objective_rules.table_readiness_problem(fields)

            if readiness is not None:
                raise ObjectiveRejection(readiness)

        project = self.validate_identifier(
            catalog["proyecto_bigquery"]
        )

        dataset = self.validate_identifier(
            catalog["dataset_bigquery"]
        )

        table = self.validate_identifier(
            catalog["tabla_bigquery"]
        )

        table_ref = f"{project}.{dataset}.{table}"

        columns: list[tuple[str, str]] = [
            ("registro_id", "STRING")
        ]

        for field in fields:
            # Un campo calculado no tiene columna fisica: su valor se calcula (fase de la vista), nunca se almacena.
            if is_calculated(field):
                continue

            field_name = self.validate_identifier(
                field["nombre_campo"]
            )

            # Un campo no puede pisar una columna interna (ni siquiera uno heredado): se rechaza antes de tocar BigQuery.
            if is_reserved(field_name):
                raise HTTPException(status_code=400, detail=MSG_RESERVED_FIELD)

            columns.append(
                (field_name, sql_type(field["tipo"]))
            )

        # Historico: columnas tecnicas de vigencia (H11), antes de las internas. `_entidad_id`/`_version`/`_vigencia_desde` NOT NULL; `_vigencia_hasta` NULL = version abierta.
        if historic:
            columns = [columns[0], *[(name, ddl) for name, ddl in temporal_sql.TECHNICAL_DDL], *columns[1:]]

        # Normal con «conservar bajas»: estado y fecha de baja. NULL = activo (solo filas heredadas).
        if not historic and catalog.get("conserva_bajas"):
            columns.extend(RETENTION_DDL)

        columns.extend([
            ("fecha_creacion", "TIMESTAMP"),
            ("fecha_actualizacion", "TIMESTAMP"),
            ("creado_por", "STRING"),
            ("actualizado_por", "STRING"),
        ])

        # Siempre se consulta BigQuery (nunca el cache): este metodo puede hacer ALTER.
        existing_table = self._fetch_table(table_ref)

        # Una tabla que ya existe sin ser de este catalogo NUNCA se adopta ni se
        # altera (409); solo se amplian tablas con las etiquetas de Catalog Manager.
        if existing_table is not None and not self._is_managed(existing_table, catalog):
            raise UnmanagedTableError()

        if existing_table is None:
            columns_sql = ",\n".join(
                f"{quote_column(name)} STRING NOT NULL"
                if name == "registro_id"
                else f"{quote_column(name)} {bq_type}"
                for name, bq_type in columns
            )

            # Sin IF NOT EXISTS: si alguien la crea entre la comprobacion y este
            # CREATE, falla (Conflict) en lugar de adoptarla en silencio. Las
            # etiquetas (validadas por ownership_labels) se fijan en el mismo DDL.
            labels = ownership_labels(catalog["catalogo_id"])
            labels_sql = ", ".join(
                f'("{key}", "{value}")' for key, value in labels.items()
            )

            query = f"""
            CREATE TABLE `{table_ref}`
            (
                {columns_sql}
            )
            OPTIONS (labels=[{labels_sql}])
            """

            try:
                bigquery_service.execute_query(query)
            except Conflict:
                raise UnmanagedTableError()

            return {
                "status": "ok",
                "message": "Tabla creada correctamente",
                "table": table_ref,
                "added_columns": [name for name, _ in columns],
            }

        existing_columns = {
            schema_field.name.upper()
            for schema_field in existing_table.schema
        }

        missing_columns = [
            (name, bq_type)
            for name, bq_type in columns
            if name.upper() not in existing_columns
        ]

        if not missing_columns:
            return {
                "status": "ok",
                "message": "La tabla ya está actualizada, no hay columnas nuevas",
                "table": table_ref,
                "added_columns": [],
            }

        add_columns_sql = ",\n".join(
            f"ADD COLUMN {quote_column(name)} {bq_type.replace(' NOT NULL', '')}"
            for name, bq_type in missing_columns
        )

        query = f"""
        ALTER TABLE `{table_ref}`
        {add_columns_sql}
        """

        bigquery_service.execute_query(query)

        return {
            "status": "ok",
            "message": "Tabla actualizada correctamente",
            "table": table_ref,
            "added_columns": [name for name, _ in missing_columns],
        }

    # --- Cancelar cambios pendientes de la tabla fisica ------------------------------------

    @invalidates_users
    @invalidates_metadata
    def cancel_pending_changes(self, catalog_id: str) -> dict:
        """Descarta lo que aun NO se materializo en la tabla fisica. La decision la toma el BACKEND con el estado REAL de BigQuery (nunca el del navegador):

        - la tabla NO existe -> es un borrador: se cancela la creacion (se eliminan los campos y el catalogo; nunca se crea la tabla). Si la tabla aparece justo antes de borrar, 409.
        - la tabla existe    -> se eliminan SOLO los campos activos normales sin columna fisica. Un campo calculado no tiene columna fisica y no cuenta como pendiente; los campos
                                que ya existen (etiqueta, orden, tipo, obligatorio) y la tabla no se tocan. Si descartarlos romperia una formula o la configuracion de imagenes, 409.
        - nada que descartar -> 200 `nothing_to_cancel` (idempotente: no borra nada).

        Las carpetas de imagenes del FTPS no se tocan (misma politica que la eliminacion definitiva A-28)."""

        catalog = self.get_catalog(catalog_id)
        self._assert_not_deleting(catalog_id)

        # Objetivos: version de control ANTES de los campos (leidos sin cache); descartar campos pendientes se hace bajo el control si puede afectar los requisitos.
        objective = objective_rules.applies(catalog)
        expected_version = self._control_version(catalog_id) if objective else None
        fields = self._fields_fresh(catalog_id) if objective else self.get_catalog_fields(catalog_id)
        bq_table = self._fetch_table(self._table_ref(catalog))          # siempre fresco: sin cache

        if bq_table is None:
            return self._cancel_catalog_creation(catalog, fields)

        if not self._is_managed(bq_table, catalog):
            raise UnmanagedTableError()

        physical = self._physical_types(bq_table)
        pending = [field for field in fields if not is_calculated(field) and field["nombre_campo"].upper() not in physical]

        if not pending:
            return {"status": "ok", "mode": "nothing_to_cancel", "removed_fields": [], "message": "No hay campos pendientes que descartar"}

        self._assert_pending_fields_removable(catalog, fields, pending)

        # Objetivos: descartar los pendientes no puede dejar sin campos contables a un tipo requerido que aun cumple (p. ej. el unico DATE activo es uno pendiente tras desactivar el anterior).
        if objective:
            discard_problem = objective_rules.pending_discard_problem(fields, [field["campo_id"] for field in pending])

            if discard_problem is not None:
                raise ObjectiveRejection(discard_problem)

        # Ultima comprobacion antes de borrar: si otro proceso creo la columna entretanto, ese campo ya no es pendiente.
        fresh = self._fetch_table(self._table_ref(catalog))

        if fresh is None or set(self._physical_types(fresh)) != set(physical):
            raise CatalogIntegrityRejection(409, MSG_TABLE_CHANGED_MEANWHILE, "table_changed_concurrently")

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        ids = [field["campo_id"] for field in pending]

        if objective:
            self._discard_pending_guarded(catalog_id, ids, expected_version)
        else:
            bigquery_service.client.query(
                f"DELETE FROM `{base}.catalogos_campos` WHERE catalogo_id = @catalog_id AND campo_id IN UNNEST(@campo_ids) AND activo = TRUE",
                job_config=bigquery.QueryJobConfig(query_parameters=[
                    bigquery.ScalarQueryParameter("catalog_id", "STRING", catalog_id),
                    bigquery.ArrayQueryParameter("campo_ids", "STRING", ids),
                ]),
            ).result()

        return {
            "status": "ok",
            "mode": "pending_fields_discarded",
            "removed_fields": [field["nombre_campo"] for field in pending],
            "removed_field_ids": ids,
            "message": "Campos pendientes descartados",
        }

    def _discard_pending_guarded(self, catalog_id: str, ids: list[str], expected_version: int) -> None:
        """Descarta los campos pendientes de un catalogo de OBJETIVOS en la transaccion con la fila de control (version comparada). La baja de TODA la creacion del catalogo
        (`_cancel_catalog_creation`) no pasa por aqui: elimina el catalogo entero, no deja un catalogo con requisitos rotos."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        script = f"""
          BEGIN TRANSACTION;

          -- 1) CONTROL: UPDATE de la fila del catalogo comparando la version leida antes de decidir.
          {self._guarded_control_step(base).strip()}

          -- 2) DESCARTE de los campos pendientes.
          DELETE FROM `{base}.catalogos_campos` WHERE catalogo_id = @catalogo_id AND campo_id IN UNNEST(@campo_ids) AND activo = TRUE;

          COMMIT TRANSACTION;
        """

        self._run_structure_transaction(
            script,
            [
                bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id),
                bigquery.ArrayQueryParameter("campo_ids", "STRING", ids),
                bigquery.ScalarQueryParameter("expected_version", "INT64", expected_version),
            ],
            catalog_id,
        )

    def _cancel_catalog_creation(self, catalog: dict, fields: list[dict]) -> dict:
        if not fields:
            return {"status": "ok", "mode": "nothing_to_cancel", "removed_fields": [], "message": "El catalogo no tiene cambios pendientes que cancelar"}

        # La tabla debe seguir sin existir JUSTO antes de borrar (otro proceso pudo crearla desde la ultima lectura): si existe, esto ya no es un borrador.
        if self._fetch_table(self._table_ref(catalog)) is not None:
            raise CatalogIntegrityRejection(409, MSG_TABLE_CHANGED_MEANWHILE, "table_changed_concurrently")

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        params = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("catalog_id", "STRING", catalog["catalogo_id"])])

        # Misma regla que A-28: los campos primero y la fila principal AL FINAL (mientras exista, un reintento puede localizar el catalogo).
        bigquery_service.client.query(f"DELETE FROM `{base}.catalogos_campos` WHERE catalogo_id = @catalog_id", job_config=params).result()
        bigquery_service.client.query(f"DELETE FROM `{base}.{FIELD_CONTROL_TABLE}` WHERE catalogo_id = @catalog_id", job_config=params).result()
        bigquery_service.client.query(f"DELETE FROM `{base}.catalogos` WHERE catalogo_id = @catalog_id AND activo = TRUE", job_config=params).result()

        return {
            "status": "ok",
            "mode": "catalog_creation_cancelled",
            "removed_fields": [field["nombre_campo"] for field in fields],
            "removed_field_ids": [field["campo_id"] for field in fields],
            "catalogo_id": catalog["catalogo_id"],
            "message": "Creacion del catalogo cancelada",
        }

    def _assert_pending_fields_removable(self, catalog: dict, fields: list[dict], pending: list[dict]) -> None:
        """409 (sin adivinar) si descartar los campos pendientes rompe la configuracion de imagenes o la formula de un campo calculado."""

        remaining = list(fields)

        for field in pending:
            problem = image_integrity.check_field_removal(catalog, remaining, field["campo_id"])

            if problem is not None:
                raise CatalogIntegrityRejection(409, f"{problem.message} Ese cambio no se puede cancelar automaticamente.", problem.code)

            remaining = [item for item in remaining if item["campo_id"] != field["campo_id"]]

        pending_ids = {field["campo_id"] for field in pending}

        for field in pending:
            dependents = [item for item in self._calculated_dependents(fields, field["campo_id"]) if item["campo_id"] not in pending_ids]

            if dependents:
                raise CatalogIntegrityRejection(
                    409,
                    f'No se puede descartar el campo "{field["nombre_campo"]}": lo usan los campos calculados '
                    f'{", ".join(item["nombre_campo"] for item in dependents)}. Elimine primero esos campos calculados.',
                    "pending_field_used_by_calculated",
                )

    # --- Lectura de registros: paginada, filtrada en SQL y con presupuesto (A-09) --------
    #
    # Nada se trae "completo" para recortar despues: busqueda, filtros, LIMIT y OFFSET se
    # ejecutan en BigQuery (el filtrado ANTES de paginar) y toda consulta lleva
    # maximum_bytes_billed y etiquetas (bq_policy). SELECT * se conserva en listado, detalle y
    # exportacion porque el esquema es dinamico: un campo agregado al catalogo puede no tener
    # aun su columna fisica y enumerar columnas haria fallar la consulta.

    @staticmethod
    def validate_paging(limit, offset) -> tuple[int, int]:
        """limit ausente -> pagina por defecto; fuera de 1..MAX_PAGE_SIZE u offset fuera de
        0..MAX_OFFSET -> 400 (rechazo explicito, no se recorta en silencio)."""

        limit = limits.default_page_size if limit is None else limit

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= limits.max_page_size:
            raise HTTPException(
                status_code=400,
                detail=f"limit debe ser un entero entre 1 y {limits.max_page_size}",
            )

        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= MAX_OFFSET:
            raise HTTPException(
                status_code=400,
                detail=f"offset debe ser un entero entre 0 y {MAX_OFFSET}",
            )

        return limit, offset

    def _data_job_config(self, operation: str, catalog: dict, params=None, **kwargs):
        return build_job_config(
            operation,
            query_parameters=params,
            organization_id=catalog.get("organizacion_id"),
            catalog_id=catalog.get("catalogo_id"),
            **kwargs,
        )

    def _run_data_query(self, sql: str, config):
        try:
            return bigquery_service.client.query(sql, job_config=config).result()
        except NotFound:
            raise HTTPException(
                status_code=404,
                detail="La tabla fisica de este catalogo aun no ha sido creada",
            )
        except BadRequest as error:
            # Red de seguridad ante una carrera (la tabla cambio entre el preflight y la consulta): SOLO un error de columna inexistente se traduce; el resto se propaga.
            if _MISSING_COLUMN_ERROR.search(str(error)):
                raise table_out_of_sync([], reading=True) from error

            raise

    def _record_filter(self, catalog_id: str, search, filters):
        """(condicion SQL, campos que referencia). Los filtros invalidos se rechazan con 400 antes de cualquier consulta."""

        fields = self.get_catalog_fields(catalog_id) if (search or filters) else []

        if fields:
            fields = reference_read.annotate_fields(fields, reference_read.specs(self.get_catalog(catalog_id)))

        return build_condition(fields, search, filters), referenced_fields(fields, search, filters)

    def _record_condition(self, catalog_id: str, search, filters):
        return self._record_filter(catalog_id, search, filters)[0]

    def get_records(
        self,
        catalog_id: str,
        limit: int | None = None,
        offset: int = 0,
        search: str | None = None,
        filters: list | None = None,
        vigencia: str | None = None,
        estado: str | None = None,
    ):
        """UNA pagina de registros (mas recientes primero). No existe una variante sin limite. Catalogo historico: por omision solo las versiones en vigor hoy (`vigencia`: `actual` | `todos`)."""

        limit, offset = self.validate_paging(limit, offset)
        catalog = self.get_catalog(catalog_id)
        table_ref = self._read_ref(catalog, catalog_id, self._vigencia_scope(catalog, vigencia))          # tabla fisica, o la vista `__calc` si el catalogo tiene campos calculados
        condition, referenced = self._record_filter(catalog_id, search, filters)

        return self._page_rows(catalog, table_ref, condition, referenced, limit, offset, state=self._state_scope(catalog, self._vigencia_scope(catalog, vigencia), estado))

    def _page_rows(self, catalog: dict, table_ref: str, condition, referenced, limit: int, offset: int, fetches=None, state: str | None = None, ordering: str | None = None) -> list[dict]:
        """UNA pagina (comprobacion previa + consulta). Es la mitad de `get_records` que no depende de nada mas que de lo ya resuelto, para poder lanzarla junto al conteo."""

        self._assert_readable(catalog, referenced, internal=("registro_id", "fecha_creacion"), **({"fetches": fetches} if fetches is not None else {}))      # el ORDER BY usa las dos

        query = f"""
        SELECT *
        FROM `{table_ref}`
        {self._scoped_where(condition, state)}
        ORDER BY {f"{ordering}, " if ordering else ""}fecha_creacion DESC, registro_id DESC
        LIMIT @page_limit OFFSET @page_offset
        """

        params = condition.params + [
            bigquery.ScalarQueryParameter("page_limit", "INT64", limit),
            bigquery.ScalarQueryParameter("page_offset", "INT64", offset),
        ]

        rows = self._run_data_query(query, self._data_job_config(OP_LIST, catalog, params))

        return reference_read.shape_rows([dict(row.items()) for row in rows], reference_read.specs(catalog))

    def count_records(
        self,
        catalog_id: str,
        search: str | None = None,
        filters: list | None = None,
        vigencia: str | None = None,
        estado: str | None = None,
    ) -> dict:
        """{"total": registros de la tabla, "matching": los que cumplen busqueda y filtros}
        con una consulta de agregacion (nunca descargando filas)."""

        catalog = self.get_catalog(catalog_id)
        table_ref = self._read_ref(catalog, catalog_id, self._vigencia_scope(catalog, vigencia))          # tabla fisica, o la vista `__calc` si el catalogo tiene campos calculados
        condition, referenced = self._record_filter(catalog_id, search, filters)

        count_ref, where = self._count_source(catalog, catalog_id, self._vigencia_scope(catalog, vigencia), table_ref, condition)
        where = self._combine(where, self._state_scope(catalog, self._vigencia_scope(catalog, vigencia), estado))

        return self._count_rows(catalog, count_ref, condition, referenced, where=where)

    def _count_rows(self, catalog: dict, table_ref: str, condition, referenced, fetches=None, after_preflight=None, where: str | None = None) -> dict:
        """Conteo (comprobacion previa + consulta); la otra mitad de `list_records_page`. `after_preflight` (PERF-3, opcional) se llama cuando la comprobacion previa ya paso y antes de la consulta."""

        self._assert_readable(catalog, referenced, **({"fetches": fetches} if fetches is not None else {}))

        if after_preflight is not None:
            after_preflight()

        scope = f" WHERE {where}" if where else ""

        if condition:
            query = f"SELECT COUNT(*) AS total, COUNTIF({condition.sql}) AS matching FROM `{table_ref}`{scope}"
        else:
            query = f"SELECT COUNT(*) AS total FROM `{table_ref}`{scope}"

        rows = list(
            self._run_data_query(query, self._data_job_config(OP_COUNT, catalog, condition.params))
        )

        row = dict(rows[0].items()) if rows else {}
        total = int(row.get("total") or 0)

        return {"total": total, "matching": int(row.get("matching", total) or 0)}

    def list_records_page(
        self,
        catalog_id: str,
        limit: int | None = None,
        offset: int = 0,
        search: str | None = None,
        filters: list | None = None,
        vigencia: str | None = None,
        estado: str | None = None,
        orden: str | None = None,
        direccion: str = "asc",
    ) -> dict:
        """Pagina + conteos. Si el offset ya queda fuera del resultado la pagina no forma parte de la respuesta.

        PERF-3: catalogo, fuente de lectura y filtros se resuelven UNA vez (antes cada consulta lo repetia; la segunda ya salia de la cache) y las dos comprobaciones previas comparten UN
        `get_table` (`TableFetches`). Ademas, en el listado SIN busqueda ni filtros y desde el principio (offset 0) la pagina se lanza a la vez que el conteo, en cuanto el conteo pasa su
        comprobacion previa: ahi la pagina es necesaria siempre que la tabla tenga filas, asi que no cuesta bytes que antes no se pagaran (con la tabla vacia no hay nada que leer). Con
        busqueda/filtros, o con offset > 0, la pagina sigue ejecutandose DESPUES del conteo y solo si el offset cae dentro del resultado (un filtro sin coincidencias o una pagina fuera de
        rango no pagan un `SELECT *` de mas). Con `PERF_PARALLEL_READS=false` todo es en serie, como antes."""

        limit, offset = self.validate_paging(limit, offset)
        warmup = reference_read.warm(catalog_id)          # CL-10: la metadata de referencias se adelanta mientras se lee el catalogo (en frio)

        try:
            catalog = self.get_catalog(catalog_id)
        finally:
            if warmup is not None:
                warmup.wait()          # ninguna lectura lanzada sobrevive a la peticion

        table_ref = self._read_ref(catalog, catalog_id, self._vigencia_scope(catalog, vigencia))
        condition, referenced = self._record_filter(catalog_id, search, filters)
        count_ref, where = self._count_source(catalog, catalog_id, self._vigencia_scope(catalog, vigencia), table_ref, condition)
        state = self._state_scope(catalog, self._vigencia_scope(catalog, vigencia), estado)
        where = self._combine(where, state)
        fetches = TableFetches(self._fetch_table)
        speculative = {}
        ordering = None

        if orden:
            ordering, ordered = order_clause(reference_read.annotate_fields(self.get_catalog_fields(catalog_id), reference_read.specs(catalog)), orden, direccion)
            referenced = [*referenced, *([] if ordered["nombre_campo"] in {f["nombre_campo"] for f in referenced} else [ordered])]

        def launch_page():
            # Un catalogo que se sabe (probablemente) vacio no lanza la pagina a ciegas: solo se pide despues del conteo y solo si el conteo encuentra filas.
            if self._probably_empty(catalog, fetches):
                return

            speculative["page"] = parallel.submit(self._page_rows, catalog, table_ref, condition, referenced, limit, offset, fetches, state, ordering)

        try:
            counts = self._count_rows(catalog, count_ref, condition, referenced, fetches, after_preflight=launch_page if (offset == 0 and not condition) else None, where=where)
            self._remember_emptiness(catalog, counts["total"])

            data = []

            if offset < counts["matching"]:
                data = speculative["page"].get() if "page" in speculative else self._page_rows(catalog, table_ref, condition, referenced, limit, offset, fetches, state, ordering)
        finally:
            if "page" in speculative:
                speculative["page"].wait()          # ninguna lectura lanzada sobrevive a la peticion (sus escrituras en la cache de metadatos podrian llegar despues de una invalidacion)

        return {
            "total": counts["matching"],
            "total_unfiltered": counts["total"],
            "limit": limit,
            "offset": offset,
            "data": data,
        }

    @staticmethod
    def _empty_hint_key(catalog: dict) -> tuple:
        return ("records_empty_hint", catalog["catalogo_id"])

    def _probably_empty(self, catalog: dict, fetches: TableFetches) -> bool:
        """PISTA (nunca la respuesta) de que la tabla fisica esta vacia, para no lanzar la pagina especulativa de un catalogo vacio (SPECULATIVE-EMPTY-CATALOG-PAGE).

        Dos fuentes, ambas gratuitas: lo que el conteo de la ultima lectura de este catalogo encontro (cache de metadatos, 30 s, se vacia con cualquier cambio de metadatos) y el
        `num_rows` de la tabla que el preflight de ESTA peticion ya leyo. Ninguna decide la respuesta: el total y la pagina salen siempre del conteo exacto de esta peticion. Una pista
        equivocada solo cambia CUANDO se lanza la pagina: si dice «vacio» y hay filas, la pagina va despues del conteo (como antes de PERF-3); si dice «hay filas» y esta vacio, se
        paga la pagina especulativa de siempre."""

        hit, remembered = metadata_cache.get(self._empty_hint_key(catalog))

        if hit and remembered is True:
            return True

        table = fetches.peek(self._table_ref(catalog))

        return isinstance(getattr(table, "num_rows", None), int) and table.num_rows == 0

    def _remember_emptiness(self, catalog: dict, total: int) -> None:
        """Guarda lo que el conteo exacto acaba de encontrar (solo es una pista: ver `_probably_empty`)."""

        metadata_cache.set(self._empty_hint_key(catalog), total == 0)

    def get_distinct_values(self, catalog_id: str, field_name: str, vigencia: str | None = None, by: str | None = None, estado: str | None = None) -> dict:
        """Valores distintos de UNA columna con su conteo (para el filtro de cabecera), hasta
        MAX_DISTINCT_VALUES. Lee solo esa columna."""

        catalog = self.get_catalog(catalog_id)
        fields = self.get_catalog_fields(catalog_id)
        field = next(
            (f for f in fields if f["nombre_campo"].upper() == str(field_name or "").upper()), None
        )

        if field is None or field["tipo"].upper() == "IMAGEN":
            raise HTTPException(status_code=400, detail="Columna no valida para filtrar")

        table_ref = self._read_ref(catalog, catalog_id, self._vigencia_scope(catalog, vigencia))
        name, tipo = field["nombre_campo"], field["tipo"]

        if by is not None:
            # Campo REFERENCIA: valores de la llave (por omision) o de la presentacion.
            spec = next((item for item in reference_read.specs(catalog) if item.field_name.upper() == name.upper()), None)

            if spec is None or by not in FILTER_BY:
                raise HTTPException(status_code=400, detail="El parametro «by» no es valido para esta columna")

            if by == "presentacion":
                name, tipo = reference_view.label_column(spec.field_name), spec.presentation_tipo

        key = key_expression(column_sql(name), tipo)

        self._assert_readable(catalog, [field])

        # «Conservar bajas»: los valores y sus conteos salen del mismo estado que la lista (por omision, activos).
        state = self._state_scope(catalog, self._vigencia_scope(catalog, vigencia), estado)
        where = f"WHERE {state}" if state else ""

        query = f"""
        SELECT {key} AS k, COUNT(*) AS n
        FROM `{table_ref}`
        {where}
        GROUP BY k
        ORDER BY k
        LIMIT @max_values
        """

        params = [bigquery.ScalarQueryParameter("max_values", "INT64", MAX_DISTINCT_VALUES + 1)]
        rows = [
            dict(row.items())
            for row in self._run_data_query(query, self._data_job_config(OP_DISTINCT, catalog, params))
        ]

        return {
            "values": [{"key": r["k"], "count": int(r["n"])} for r in rows[:MAX_DISTINCT_VALUES]],
            "truncated": len(rows) > MAX_DISTINCT_VALUES,
        }

    def export_max_rows(self, column_count: int) -> int:
        """Filas exportables: el tope de filas y, ademas, filas x columnas <= MAX_EXPORT_CELLS
        (el archivo se arma en memoria)."""

        return max(1, min(limits.max_export_rows, MAX_EXPORT_CELLS // max(column_count, 1)))

    def export_records(
        self,
        catalog_id: str,
        search: str | None = None,
        filters: list | None = None,
        column_count: int = 1,
        field_names: list[str] | None = None,
        vigencia: str | None = None,
        estado: str | None = None,
    ) -> list[dict]:
        """Registros a exportar (mas antiguos primero), con busqueda y filtros en SQL. La
        consulta pide max+1 filas y se corta al pasar el maximo: nunca se descarga una tabla
        grande para descubrir despues que no cabe (400).

        A-30: con `field_names` solo se leen de BigQuery las columnas que van al archivo (minimizacion): las
        columnas internas (registro_id, fechas, usuarios) no salen de la tabla. Los nombres vienen del esquema del
        catalogo y se citan; nunca del cliente."""

        max_rows = self.export_max_rows(column_count)
        select_list = ", ".join(quote_column(name) for name in field_names) if field_names else "*"
        catalog = self.get_catalog(catalog_id)
        scope = self._vigencia_scope(catalog, vigencia)
        table_ref = self._read_ref(catalog, catalog_id, scope)          # tabla fisica, o la vista `__calc` si el catalogo tiene campos calculados
        condition, referenced = self._record_filter(catalog_id, search, filters)

        # Columnas que la consulta referencia: las exportadas, las de busqueda/filtros y las del ORDER BY. Con `*` no se referencia ninguna columna dinamica; con `field_names`,
        # las calculadas no tienen columna fisica (salen de la vista) y `_assert_readable` no las exige.
        exported = []

        if field_names:
            by_name = {f["nombre_campo"].upper(): f for f in self.get_catalog_fields(catalog_id)}
            exported = [by_name.get(str(name).upper(), {"nombre_campo": name}) for name in field_names]

        # Exportacion historica (H-C, todas las versiones): las versiones de una entidad salen juntas y en orden de version.
        order_by = "ORDER BY fecha_creacion ASC, registro_id ASC"          # texto fijo del servidor (nunca del cliente)
        internal = ("registro_id", "fecha_creacion")

        if scope == "todos":
            order_by = "ORDER BY `_entidad_id` ASC, `_version` ASC, registro_id ASC"          # = temporal_versions.COL_ENTITY / COL_VERSION
            internal = (*internal, temporal_versions.COL_ENTITY, temporal_versions.COL_VERSION)

        self._assert_readable(catalog, [*referenced, *exported], internal=internal)

        # CAT-LOOKUP: cada referencia exportada sale tambien con su presentacion y su estado (columnas de `__ref`, renombradas a la cabecera del archivo).
        derived = reference_read.export_selection(reference_read.specs(catalog), field_names) if field_names else []

        if derived:
            select_list += ", " + ", ".join(quote_column(source) for source, _ in derived)

        state = self._state_scope(catalog, scope, estado)

        # Exportando inactivos o todos, el archivo lleva las columnas de estado (sin ellas las filas serian indistinguibles). NULL = activo.
        if field_names and catalog.get("conserva_bajas") and estado in ("inactivos", "todos"):
            select_list += ", COALESCE(`_activo`, TRUE) AS `_activo`, `_fecha_baja`"

        query = f"""
        SELECT {select_list}
        FROM `{table_ref}`
        {self._scoped_where(condition, state)}
        {order_by}
        LIMIT @export_limit
        """

        params = condition.params + [bigquery.ScalarQueryParameter("export_limit", "INT64", max_rows + 1)]
        rows = []

        for row in self._run_data_query(query, self._data_job_config(OP_EXPORT, catalog, params)):
            if len(rows) >= max_rows:
                raise ExportTooLarge(max_rows)

            item = dict(row.items())

            for source, header in derived:
                item[header] = item.pop(source, None)

            rows.append(item)

        return rows

    def get_record(
        self,
        catalog_id: str,
        registro_id: str
    ):
        catalog = self.get_catalog(catalog_id)

        project = self.validate_identifier(
            catalog["proyecto_bigquery"]
        )

        dataset = self.validate_identifier(
            catalog["dataset_bigquery"]
        )

        table = self.validate_identifier(
            catalog["tabla_bigquery"]
        )

        # Tabla fisica, o la vista `__calc` (con los valores calculados) si el catalogo tiene campos calculados.
        read_ref = self._read_ref(catalog, catalog_id)

        self.assert_managed_table(catalog)

        query = f"""
        SELECT *
        FROM `{read_ref}`
        WHERE registro_id = @registro_id
        LIMIT 1
        """

        job_config = self._data_job_config(
            OP_DETAIL,
            catalog,
            [
                bigquery.ScalarQueryParameter(
                    "registro_id",
                    "STRING",
                    registro_id,
                )
            ],
        )

        rows = bigquery_service.client.query(
            query,
            job_config=job_config,
        ).result()

        result = [
            dict(row.items())
            for row in rows
        ]

        if not result:
            raise HTTPException(
                status_code=404,
                detail="Registro no encontrado",
            )

        return reference_read.shape_rows(result, reference_read.specs(catalog))[0]

    def get_record_image_files(
        self,
        catalog_id: str,
        registro_id: str
    ):
        fields = self.get_catalog_fields(
            catalog_id
        )

        image_fields = [
            field["nombre_campo"]
            for field in fields
            if field["tipo"].upper() == "IMAGEN"
        ]

        if not image_fields:
            return []

        record = self.get_record(
            catalog_id=catalog_id,
            registro_id=registro_id,
        )

        files = []

        for field_name in image_fields:
            filename = record.get(field_name)

            if filename:
                files.append(
                    {
                        "field_name": field_name,
                        "filename": str(filename),
                    }
                )

        return files

    def create_record(
        self,
        catalog_id: str,
        data: dict,
        user: str,
    ):
        registro_id = str(uuid.uuid4())
        insert = self.prepare_record_insert(catalog_id, data, user, registro_id)

        # CAT-LOOKUP etapa 2: con llave o referencias, el alta es una transaccion bajo las tablas de control (reintento acotado ante abortos).
        if insert.get("guarded") is not None:
            reference_guard.execute(insert["guarded"], insert["plain_config"])
        else:
            bigquery_service.client.query(
                insert["query"],
                job_config=insert["job_config"](),
            ).result()

        return {
            "status": "ok",
            "message": MSG_RECORD_CREATED,
            "registro_id": registro_id,
        }

    def prepare_record_insert(self, catalog_id: str, data: dict, user: str, registro_id: str, one_fetch: bool = False) -> dict:
        """Todo lo que ocurre ANTES de escribir un alta normal (validaciones y preflights). Devuelve el catalogo, el SQL y una FABRICA de la configuracion del job. No escribe.
        `one_fetch` (E3): las dos comprobaciones de la tabla fisica comparten una sola lectura, tambien sin proteccion."""

        require_actor(user)

        catalog = self.get_catalog(catalog_id)

        # Catalogo historico: una alta es una ENTIDAD con su primera version (temporal_service); este camino nunca escribe sus tablas (faltarian las columnas de vigencia).
        if catalog_vigencia.is_historic(catalog):
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_RECORD_OPERATION_REQUIRED)

        fields = self.get_catalog_fields(catalog_id)

        project = self.validate_identifier(
            catalog["proyecto_bigquery"]
        )

        dataset = self.validate_identifier(
            catalog["dataset_bigquery"]
        )

        table = self.validate_identifier(
            catalog["tabla_bigquery"]
        )

        allowed_fields = {
            field["nombre_campo"]: field
            for field in fields
        }

        for key in data.keys():
            if key not in allowed_fields:
                raise HTTPException(
                    status_code=400,
                    detail=f"Campo no permitido: {key}",
                )

            if is_calculated(allowed_fields[key]):
                raise HTTPException(status_code=400, detail=f"El campo {key} es calculado y no admite captura manual")

        # CAT-LOOKUP etapa 2: plan de llaves/referencias (None = catalogo no involucrado o metadata sin migrar). Normaliza la llave y las referencias antes de validar.
        with reference_guard.record_tables() as seen_tables:
            guard_plan = reference_guard.involved_plan(catalog)

        normalized_refs = {}

        if guard_plan is not None:
            data, normalized_refs = reference_guard.clean_input(guard_plan, data, creating=True)

        required_observation.observe_create("record_create", catalog_id, fields, data)      # E1: solo registra; la validacion sigue abajo
        required_enforcement.check_create(fields, data)          # D2: solo con REQUIRED_FIELD_ENFORCEMENT=on

        for field in fields:
            field_name = field["nombre_campo"]

            if field["obligatorio"]:
                if field_name not in data:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Campo obligatorio faltante: {field_name}",
                    )

                if data[field_name] is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Campo obligatorio vacio: {field_name}",
                    )

        # Limites de entrada (STRING 120 caracteres, INT64/NUMERIC 12 digitos): se rechaza ANTES de armar o ejecutar cualquier escritura.
        data = dict(data)

        for field in fields:
            if field["nombre_campo"] in data:
                data[field["nombre_campo"]] = prepare_field_value(field, data[field["nombre_campo"]])

        columns = [
            "`registro_id`"
        ]

        parameter_names = [
            "@registro_id"
        ]

        query_parameters = [
            bigquery.ScalarQueryParameter(
                "registro_id",
                "STRING",
                registro_id,
            )
        ]

        for field in fields:
            field_name = field["nombre_campo"]

            if field_name not in data:
                continue

            field_type = field["tipo"].upper()
            bq_type = sql_type(field_type)           # allowlist: un tipo arbitrario nunca llega al SQL

            value = data[field_name]

            # Un campo IMAGEN solo guarda nombres de archivo validos (nunca rutas).
            if field_type == "IMAGEN":
                value = clean_image_value(field_name, value)

            columns.append(quote_column(field_name))

            # Parametro posicional: el nombre del campo nunca forma parte del nombre del parametro.
            parameter_name = f"field_{len(columns)}"

            parameter_names.append(
                f"@{parameter_name}"
            )

            query_parameters.append(
                bigquery.ScalarQueryParameter(
                    parameter_name,
                    bq_type,
                    value,
                )
            )

        columns.extend([
            "`fecha_creacion`",
            "`fecha_actualizacion`",
            "`creado_por`",
            "`actualizado_por`",
        ])

        parameter_names.extend([
            "CURRENT_TIMESTAMP()",
            "CURRENT_TIMESTAMP()",
            "@creado_por",
            "@actualizado_por",
        ])

        # Un catalogo con columna de estado escribe `_activo` explicito en cada alta (NULL solo significa activo heredado).
        if guard_plan is not None and guard_plan.guards_inactive:
            columns.append("`_activo`")
            parameter_names.append("TRUE")

        query_parameters.extend([
            bigquery.ScalarQueryParameter(
                "creado_por",
                "STRING",
                user,
            ),
            bigquery.ScalarQueryParameter(
                "actualizado_por",
                "STRING",
                user,
            ),
        ])

        # La entrada ya esta validada; antes de escribir se comprueba la propiedad y que la tabla fisica tenga TODAS las columnas del INSERT (409 table_out_of_sync, no un 500).
        # Protegido: ambas comprobaciones comparten el `get_table` que el plan ya hizo en esta peticion. Sin proteccion, el camino de siempre.
        shared = {"fetches": TableFetches(self._fetch_table, seen_tables)} if guard_plan is not None or one_fetch else {}
        self.assert_managed_table(catalog, **shared)
        self.assert_physical_columns(
            catalog,
            ["registro_id", *[field["nombre_campo"] for field in fields if field["nombre_campo"] in data], *INTERNAL_COLUMNS],
            **shared,
        )

        columns_sql = ", ".join(columns)
        values_sql = ", ".join(parameter_names)

        query = f"""
        INSERT INTO `{project}.{dataset}.{table}`
        (
            {columns_sql}
        )
        VALUES
        (
            {values_sql}
        )
        """

        if guard_plan is not None:
            script = reference_guard.insert_script(guard_plan, normalized_refs, "@registro_id", query)

            def guarded_config():
                config = self._data_job_config(OP_RECORD_INSERT, catalog, list(query_parameters) + list(script.params), kind="dml")
                reference_guard.labels_for(config)

                return config

            def plain_config():
                return self._data_job_config(OP_RECORD_INSERT, catalog, query_parameters, kind="dml")

            return {"catalog": catalog, "query": script.text(), "job_config": guarded_config, "guarded": script, "plain_config": plain_config}

        return {
            "catalog": catalog,
            "query": query,
            "job_config": lambda: self._data_job_config(OP_RECORD_INSERT, catalog, query_parameters, kind="dml"),
            "insert": {"table": f"{project}.{dataset}.{table}", "columns": columns, "values": parameter_names, "params": query_parameters},          # E3: une varias altas en una sentencia
        }

    def update_record(
        self,
        catalog_id: str,
        registro_id: str,
        data: dict,
        user: str,
        current_record: dict | None = None,
        _temporal: bool = False,
    ):
        require_actor(user)

        catalog = self.get_catalog(catalog_id)

        # Catalogo historico: solo la CORRECCION de `temporal_service` (campos no versionados de una version) puede actualizar en sitio; nunca por este camino directo.
        if catalog_vigencia.is_historic(catalog) and not _temporal:
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_RECORD_OPERATION_REQUIRED)

        fields = self.get_catalog_fields(catalog_id)

        project = self.validate_identifier(
            catalog["proyecto_bigquery"]
        )

        dataset = self.validate_identifier(
            catalog["dataset_bigquery"]
        )

        table = self.validate_identifier(
            catalog["tabla_bigquery"]
        )

        allowed_fields = {
            field["nombre_campo"]: field
            for field in fields
        }

        if not data:
            raise HTTPException(
                status_code=400,
                detail="No se enviaron campos para actualizar",
            )

        for key in data.keys():
            if key not in allowed_fields:
                raise HTTPException(
                    status_code=400,
                    detail=f"Campo no permitido: {key}",
                )

            if is_calculated(allowed_fields[key]):
                raise HTTPException(status_code=400, detail=f"El campo {key} es calculado y no admite captura manual")

        # CAT-LOOKUP etapa 2: plan de llaves/referencias (tambien en la correccion historica, que no puede cambiar la clave pero si campos REFERENCIA no versionados).
        with reference_guard.record_tables() as seen_tables:
            guard_plan = reference_guard.involved_plan(catalog)

        normalized_refs = {}

        if guard_plan is not None:
            data, normalized_refs = reference_guard.clean_input(guard_plan, data, creating=False)

        # E1: solo registra (una correccion historica llega aqui con `_temporal`).
        required_observation.observe_update("historic_correction" if _temporal else "record_update", catalog_id, fields, data, current_record)
        required_enforcement.check_update(fields, data, current_record)          # D2: solo con REQUIRED_FIELD_ENFORCEMENT=on

        # Limites de entrada: solo sobre lo que se modifica. Un valor existente que se reenvia sin cambios (dato anterior al limite) no obliga a corregirlo.
        data = dict(data)

        for key, value in list(data.items()):
            if current_record is not None and key in current_record and str(current_record.get(key)) == str(value):
                continue

            data[key] = prepare_field_value(allowed_fields[key], value)

        set_clauses = []

        query_parameters = [
            bigquery.ScalarQueryParameter(
                "registro_id",
                "STRING",
                registro_id,
            ),
            bigquery.ScalarQueryParameter(
                "actualizado_por",
                "STRING",
                user,
            ),
        ]

        for position, (key, value) in enumerate(data.items()):
            field = allowed_fields[key]
            field_type = field["tipo"].upper()
            bq_type = sql_type(field_type)           # allowlist: un tipo arbitrario nunca llega al SQL

            # Un campo IMAGEN solo guarda nombres de archivo validos (nunca rutas).
            if field_type == "IMAGEN":
                value = clean_image_value(key, value)

            # La columna sale del esquema autorizado del catalogo (allowed_fields) y se cita; el valor va como parametro.
            parameter_name = f"field_{position}"

            set_clauses.append(
                f"{quote_column(key)} = @{parameter_name}"
            )

            query_parameters.append(
                bigquery.ScalarQueryParameter(
                    parameter_name,
                    bq_type,
                    value,
                )
            )

        set_clauses.append(
            "`fecha_actualizacion` = CURRENT_TIMESTAMP()"
        )

        set_clauses.append(
            "`actualizado_por` = @actualizado_por"
        )

        shared = {"fetches": TableFetches(self._fetch_table, seen_tables)} if guard_plan is not None else {}
        self.assert_managed_table(catalog, **shared)
        self.assert_physical_columns(catalog, ["registro_id", *data.keys(), "fecha_actualizacion", "actualizado_por"], **shared)

        set_sql = ",\n".join(set_clauses)

        query = f"""
        UPDATE `{project}.{dataset}.{table}`
        SET
            {set_sql}
        WHERE registro_id = @registro_id
        """

        if guard_plan is not None:
            # Transaccion protegida: un registro inexistente se informa con el mismo 404 (REFERENCE_RECORD_NOT_FOUND) y no escribe nada.
            script = reference_guard.update_script(guard_plan, normalized_refs, "@registro_id", query)

            with reference_guard.record_not_found_as_404():
                reference_guard.execute(script, lambda: self._data_job_config(OP_RECORD_UPDATE, catalog, query_parameters, kind="dml"))

            return {
                "status": "ok",
                "message": "Registro actualizado correctamente",
                "registro_id": registro_id,
            }

        job_config = self._data_job_config(
            OP_RECORD_UPDATE, catalog, query_parameters, kind="dml"
        )

        job = bigquery_service.client.query(
            query,
            job_config=job_config,
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            raise HTTPException(
                status_code=404,
                detail="Registro no encontrado",
            )

        return {
            "status": "ok",
            "message": "Registro actualizado correctamente",
            "registro_id": registro_id,
        }

    def deactivate_record(self, catalog_id: str, registro_id: str, user: str) -> dict:
        """Baja logica de un registro de un Normal con «conservar bajas»: la fila, su llave y sus imagenes permanecen."""

        return self._set_record_status(self._retention_catalog(catalog_id), registro_id, active=False, user=user)

    def reactivate_record(self, catalog_id: str, registro_id: str, user: str) -> dict:
        """Reactiva un registro dado de baja. El rol (ADMIN o SUPER_ADMIN) lo comprueba la ruta antes."""

        return self._set_record_status(self._retention_catalog(catalog_id), registro_id, active=True, user=user)

    def _retention_catalog(self, catalog_id: str) -> dict:
        catalog = self.get_catalog(catalog_id)

        if catalog_vigencia.is_historic(catalog) or not catalog.get("conserva_bajas"):
            raise HTTPException(status_code=409, detail="Este catálogo no conserva registros dados de baja.")

        return catalog

    def _set_record_status(self, catalog: dict, registro_id: str, *, active: bool, user: str | None = None) -> dict:
        """Baja o reactivacion bajo los controles de CAT-LOOKUP (UNA transaccion; 0 filas = no encontrado en ese estado)."""

        require_actor(user)
        self.assert_managed_table(catalog, fresh=True)
        script = (reference_guard.record_reactivation_script if active else reference_guard.record_deactivation_script)(catalog, registro_id)

        with reference_guard.record_not_found_as_404():
            reference_guard.execute(script, lambda: self._data_job_config(
                OP_RECORD_DELETE, catalog, [bigquery.ScalarQueryParameter("actualizado_por", "STRING", user)], kind="dml",
            ))

        return {
            "status": "ok",
            "message": "Registro reactivado correctamente" if active else "Registro dado de baja correctamente",
            "registro_id": registro_id,
            "activo": active,
        }

    def delete_record(
        self,
        catalog_id: str,
        registro_id: str
    ):
        catalog = self.get_catalog(catalog_id)

        # Catalogo historico: un registro no se elimina fisicamente (se da de baja: cierra la vigencia).
        if catalog_vigencia.is_historic(catalog):
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_DELETE_NOT_ALLOWED)

        project = self.validate_identifier(
            catalog["proyecto_bigquery"]
        )

        dataset = self.validate_identifier(
            catalog["dataset_bigquery"]
        )

        table = self.validate_identifier(
            catalog["tabla_bigquery"]
        )

        # CAT-LOOKUP etapa 2 (P4, §26): con llave declarada no hay borrado fisico ordinario. Otro catalogo involucrado borra bajo sus controles.
        guard_plan = reference_guard.delete_plan(catalog)

        # Operacion destructiva: se consulta BigQuery siempre (sin cache).
        self.assert_managed_table(catalog, fresh=True)

        # E2: un registro creado con clave no se borra sin evidencia de su CREATE_RECORD (los demas no cuestan ninguna consulta).
        keyed_audit.assure_before_delete(catalog, f"{project}.{dataset}.{table}", registro_id)

        query = f"""
        DELETE FROM `{project}.{dataset}.{table}`
        WHERE registro_id = @registro_id
        """

        if guard_plan is not None:
            script = reference_guard.delete_script(guard_plan, "@registro_id", query)

            with reference_guard.record_not_found_as_404():
                reference_guard.execute(script, lambda: self._data_job_config(
                    OP_RECORD_DELETE, catalog, [bigquery.ScalarQueryParameter("registro_id", "STRING", registro_id)], kind="dml",
                ))

            return {
                "status": "ok",
                "message": "Registro eliminado correctamente",
                "registro_id": registro_id,
            }

        job_config = self._data_job_config(
            OP_RECORD_DELETE,
            catalog,
            [
                bigquery.ScalarQueryParameter(
                    "registro_id",
                    "STRING",
                    registro_id,
                )
            ],
            kind="dml",
        )

        job = bigquery_service.client.query(
            query,
            job_config=job_config,
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            raise HTTPException(
                status_code=404,
                detail="Registro no encontrado",
            )

        return {
            "status": "ok",
            "message": "Registro eliminado correctamente",
            "registro_id": registro_id,
        }

    def update_image_field(
        self,
        catalog_id: str,
        registro_id: str,
        field_name: str,
        filename: str,
        user: str,
    ):
        require_actor(user)

        # Ultima barrera: solo se guarda un nombre de archivo valido.
        filename = clean_image_value(field_name, filename)

        catalog = self.get_catalog(catalog_id)
        fields = self.get_catalog_fields(catalog_id)

        project = self.validate_identifier(
            catalog["proyecto_bigquery"]
        )

        dataset = self.validate_identifier(
            catalog["dataset_bigquery"]
        )

        table = self.validate_identifier(
            catalog["tabla_bigquery"]
        )

        image_fields = {
            field["nombre_campo"]
            for field in fields
            if field["tipo"].upper() == "IMAGEN"
        }

        if field_name not in image_fields:
            raise HTTPException(
                status_code=400,
                detail=f"El campo {field_name} no es de tipo IMAGEN",
            )

        field_column = quote_column(field_name)

        self.assert_managed_table(catalog)
        self.assert_physical_columns(catalog, ["registro_id", field_name, "fecha_actualizacion", "actualizado_por"])

        query = f"""
        UPDATE `{project}.{dataset}.{table}`
        SET
            {field_column} = @filename,
            fecha_actualizacion = CURRENT_TIMESTAMP(),
            actualizado_por = @actualizado_por
        WHERE registro_id = @registro_id
        """

        guard_plan = reference_guard.involved_plan(catalog)

        if guard_plan is not None:
            script = reference_guard.update_script(guard_plan, {}, "@registro_id", query)
            image_parameters = [
                bigquery.ScalarQueryParameter("filename", "STRING", filename),
                bigquery.ScalarQueryParameter("actualizado_por", "STRING", user),
                bigquery.ScalarQueryParameter("registro_id", "STRING", registro_id),
            ]

            with reference_guard.record_not_found_as_404():
                reference_guard.execute(script, lambda: self._data_job_config(OP_RECORD_UPDATE, catalog, image_parameters, kind="dml"))

            return True

        job_config = self._data_job_config(
            OP_RECORD_UPDATE,
            catalog,
            [
                bigquery.ScalarQueryParameter(
                    "filename",
                    "STRING",
                    filename,
                ),
                bigquery.ScalarQueryParameter(
                    "actualizado_por",
                    "STRING",
                    user,
                ),
                bigquery.ScalarQueryParameter(
                    "registro_id",
                    "STRING",
                    registro_id,
                ),
            ],
            kind="dml",
        )

        job = bigquery_service.client.query(
            query,
            job_config=job_config,
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            raise HTTPException(
                status_code=404,
                detail="Registro no encontrado",
            )

        return True

    def prepare_image_update(self, catalog_id: str, registro_id: str, field_name: str, filename: str, user: str, previous: str | None) -> dict:
        """E3: cambio del nombre de la foto de un registro para confirmarlo junto con su operacion (misma forma que `prepare_record_insert`). Solo escribe si el registro sigue teniendo
        la foto `previous`. No escribe."""

        require_actor(user)
        filename = clean_image_value(field_name, filename)
        catalog = self.get_catalog(catalog_id)
        column = quote_column(field_name)

        if field_name not in {field["nombre_campo"] for field in self.get_catalog_fields(catalog_id) if field["tipo"].upper() == "IMAGEN"}:
            raise HTTPException(status_code=400, detail=f"El campo {field_name} no es de tipo IMAGEN")

        self.assert_managed_table(catalog)
        self.assert_physical_columns(catalog, ["registro_id", field_name, "fecha_actualizacion", "actualizado_por"])

        query = f"""
        UPDATE `{self._table_ref(catalog)}`
        SET {column} = @filename, fecha_actualizacion = CURRENT_TIMESTAMP(), actualizado_por = @actualizado_por
        WHERE registro_id = @registro_id AND IFNULL({column}, '') = @previous
        """
        parameters = [bigquery.ScalarQueryParameter(name, "STRING", value)
                      for name, value in (("filename", filename), ("actualizado_por", user), ("registro_id", registro_id), ("previous", previous or ""))]

        def config():
            return self._data_job_config(OP_RECORD_UPDATE, catalog, parameters, kind="dml")

        guard_plan = reference_guard.involved_plan(catalog)
        prepared = {"catalog": catalog, "query": query, "job_config": config}

        if guard_plan is not None:
            prepared.update(guarded=reference_guard.update_script(guard_plan, {}, "@registro_id", query), plain_config=config)

        return prepared

    def update_image_filename(
        self,
        catalog_id: str,
        registro_id: str,
        field_name: str,
        filename: str,
        user: str,
    ):
        return self.update_image_field(
            catalog_id=catalog_id,
            registro_id=registro_id,
            field_name=field_name,
            filename=filename,
            user=user,
        )

    @staticmethod
    def _validate_retention(value, tipo_catalogo: str, modo_vigencia: str) -> bool:
        """`conserva_bajas` al crear. Se valida antes de cualquier efecto: booleano JSON, catalogo normal sin historico y metadata migrada."""

        if value in (None, False):
            return False

        if value is not True:
            raise HTTPException(status_code=400, detail="«conserva_bajas» debe ser verdadero o falso.")

        if tipo_catalogo != "normal" or catalog_vigencia.is_historic({"modo_vigencia": modo_vigencia}):
            raise HTTPException(status_code=400, detail="Conservar registros dados de baja solo aplica a catálogos normales (un histórico ya conserva su historial).")

        from app.services.reference_key_service import schema_present

        if not schema_present():
            raise HTTPException(status_code=409, detail="Conservar registros dados de baja aún no está disponible en este entorno.")

        return True

    @staticmethod
    def _validate_history_auto(value, modo_vigencia: str) -> tuple[str, str] | None:
        """(campo_fecha_inicio, campo_disparador) del historico automatico, o None. Se valida antes de cualquier efecto."""

        if value is None:
            return None

        if not isinstance(value, dict) or set(value) != {"campo_fecha_inicio", "campo_disparador"}:
            raise HTTPException(status_code=400, detail="«historico_auto» requiere exactamente campo_fecha_inicio y campo_disparador.")

        if not catalog_vigencia.is_historic({"modo_vigencia": modo_vigencia}):
            raise HTTPException(status_code=400, detail="El histórico automático solo aplica a catálogos con historial por vigencia.")

        start = validate_new_field_name(value["campo_fecha_inicio"])
        trigger = validate_new_field_name(value["campo_disparador"])

        if start.upper() == trigger.upper():
            raise HTTPException(status_code=400, detail="La fecha inicial y el campo que genera versiones deben ser distintos.")

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"

        if not any(column.name == "campo_fecha_inicio" for column in bigquery_service.client.get_table(f"{base}.catalogos").schema):
            raise HTTPException(status_code=409, detail="El histórico automático aún no está disponible en este entorno.")

        return start, trigger

    def _create_history_auto_fields(self, catalog_id: str, names: tuple[str, str], first_order: int, user: str) -> None:
        """Los dos campos predefinidos de un historico automatico recien creado: la fecha inicial (DATE) y el que genera versiones (STRING, obligatorio y versionado)."""

        for offset, (name, tipo, required) in enumerate(((names[0], "DATE", False), (names[1], "STRING", True))):
            self.create_catalog_field(
                catalog_id=catalog_id, nombre_campo=name, etiqueta=name.replace("_", " ").capitalize(), tipo=tipo, obligatorio=required,
                orden=first_order + offset, user=user, check_physical=False, fresh_catalog=True,
            )

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        bigquery_service.client.query(
            f"UPDATE `{base}.catalogos_campos` SET versionado = TRUE WHERE catalogo_id = @catalogo_id AND nombre_campo = @nombre_campo",
            job_config=bigquery.QueryJobConfig(query_parameters=[
                bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id), bigquery.ScalarQueryParameter("nombre_campo", "STRING", names[1]),
            ]),
        ).result()

    @invalidates_metadata
    def create_catalog(
        self,
        organization_id: str,
        nombre: str,
        descripcion: str,
        tabla_bigquery: str,
        permite_imagenes: bool = False,
        campo_nombre_imagen: str | None = None,
        *,
        # Actor (obligatorio, por nombre): el usuario_id de quien crea el catalogo o SYSTEM_ACTOR.
        user: str,
        # Si es False no se crea el campo FOTO (lo usa la importacion desde
        # archivo, que lo crea ella misma respetando las columnas del archivo).
        create_image_field: bool = True,
        # Nombre (humano, sin ruta) de la carpeta de imagenes de ESTE catalogo dentro de la carpeta FTP de la organizacion. Obligatorio si permite_imagenes.
        carpeta_imagenes: str | None = None,
        # Tipo de catalogo (`normal` | `objetivos`), inmutable despues de crear el catalogo (v1). Por omision `normal`: los clientes anteriores no lo envian.
        tipo_catalogo: str | None = None,
        # Modo de vigencia (`actual` | `historico`), ortogonal al tipo e inmutable despues de crear (H4/H9). Por omision `actual`: los clientes anteriores no lo envian.
        modo_vigencia: str | None = None,
        # Dataset destino elegido (opcional). Ausente = default de la organizacion. El PROYECTO nunca se elige: es el de la organizacion. Se valida en `catalog_dataset_service` (allowlist + barrera +
        # existencia) ANTES de cualquier insercion, carpeta o campo; inmutable despues de crear el catalogo (D8).
        dataset_bigquery: str | None = None,
        # «Conservar registros dados de baja» (solo catalogos NORMALES sin historico, solo al crear e irreversible).
        conserva_bajas: bool = False,
        # Historico AUTOMATICO: {"campo_fecha_inicio": nombre, "campo_disparador": nombre}. Crea ambos campos; solo con modo «historico».
        historico_auto: dict | None = None,
    ):
        require_actor(user)

        # Se valida ANTES de cualquier consulta, carpeta FTPS o insercion: un tipo invalido, u objetivos con imagenes, no deja estado parcial.
        tipo_catalogo = catalog_type.validate_creation(tipo_catalogo, permite_imagenes)
        modo_vigencia = catalog_vigencia.validate_creation(modo_vigencia, tipo_catalogo, permite_imagenes)

        conserva_bajas = self._validate_retention(conserva_bajas, tipo_catalogo, modo_vigencia)
        history_names = self._validate_history_auto(historico_auto, modo_vigencia)

        # Un historico no admite subir fotos: se toman por el nombre de archivo, asi que el campo que las nombra es obligatorio.
        if permite_imagenes and catalog_vigencia.is_historic({"modo_vigencia": modo_vigencia}) and not str(campo_nombre_imagen or "").strip():
            raise HTTPException(status_code=400, detail="En un catálogo histórico con imágenes indica el campo que trae el nombre de cada foto.")

        organization = self.get_organization(
            organization_id
        )

        if campo_nombre_imagen:
            # A-29: se valida ANTES de insertar el catalogo (si no, quedaria un catalogo sin su campo de nombre).
            campo_nombre_imagen = validate_new_field_name(campo_nombre_imagen.upper())

        catalog_id = str(uuid.uuid4())

        # F-B: unico resolver de destino (default si se omite; allowlist -> barrera -> existencia). Falla cerrada y antes de cualquier efecto.
        project, dataset = catalog_dataset_service.resolve(organization, organization_id, dataset_bigquery)

        table = self.validate_identifier(
            tabla_bigquery
        )

        # Lectura RAPIDA y NO autoritativa (corta los duplicados evidentes ANTES de tocar el FTPS). La garantia real es la transaccion de mas abajo (CONTROL -> COMPROBAR -> INSERTAR):
        # entre esta lectura y el INSERT puede colarse otra peticion, y la transaccion es lo que lo impide.
        identity_params = [
            bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id),
            bigquery.ScalarQueryParameter("nombre", "STRING", nombre),
            bigquery.ScalarQueryParameter("tabla_bigquery", "STRING", table),
            bigquery.ScalarQueryParameter("proyecto_bigquery", "STRING", project),
            bigquery.ScalarQueryParameter("dataset_bigquery", "STRING", dataset),
        ]

        def precheck_conflict() -> str | None:
            rows = bigquery_service.client.query(
                catalog_identity.precheck_sql(f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"),
                job_config=bigquery.QueryJobConfig(query_parameters=identity_params),
            ).result()

            return catalog_identity.classify_precheck_rows([dict(row.items()) for row in rows], organization_id, nombre, table, project, dataset)

        code = precheck_conflict()

        if code is not None:
            raise catalog_identity.conflict(code, nombre, table)

        # A-06: un catalogo nuevo solo puede usar un nombre de tabla libre; si ya
        # existe en el dataset (p. ej. una tabla de BI) no se adopta.
        self.assert_table_name_free(
            self.validate_identifier(project),
            self.validate_identifier(dataset),
            table,
        )

        # Carpeta de imagenes propia del catalogo: se valida, se comprueba que ningun otro catalogo de la organizacion la use y se crea (o reutiliza) en el FTPS ANTES de
        # registrar el catalogo. Un catalogo con imagenes nunca queda apuntando a una carpeta que no existe.
        folder_plan = None

        if permite_imagenes:
            folder_plan = catalog_folder_service.prepare(
                organization, carpeta_imagenes, self._image_catalogs(organization_id)
            )

        # Columnas y valores de la fila principal. NO es un INSERT suelto: `catalog_identity.creation_script` los arma como `INSERT ... SELECT ... WHERE NOT EXISTS (identidad)` DENTRO de la
        # transaccion de unicidad (ver mas abajo); nunca se envian por separado.
        catalog_columns = """
            catalogo_id,
            organizacion_id,
            nombre,
            descripcion,
            proyecto_bigquery,
            dataset_bigquery,
            tabla_bigquery,
            permite_imagenes,
            tipo_catalogo,
            modo_vigencia,
            storage_id,
            ruta_imagenes,
            url_publica_imagenes,
            campo_nombre_imagen,
            activo,
            fecha_creacion,
            fecha_actualizacion,
            creado_por
        """
        catalog_values = """
            @catalogo_id,
            @organizacion_id,
            @nombre,
            @descripcion,
            @proyecto_bigquery,
            @dataset_bigquery,
            @tabla_bigquery,
            @permite_imagenes,
            @tipo_catalogo,
            @modo_vigencia,
            NULL,
            @ruta_imagenes,
            @url_publica_imagenes,
            @campo_nombre_imagen,
            TRUE,
            CURRENT_TIMESTAMP(),
            CURRENT_TIMESTAMP(),
            @creado_por
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "catalogo_id",
                    "STRING",
                    catalog_id,
                ),
                bigquery.ScalarQueryParameter(
                    "organizacion_id",
                    "STRING",
                    organization_id,
                ),
                bigquery.ScalarQueryParameter(
                    "nombre",
                    "STRING",
                    nombre,
                ),
                bigquery.ScalarQueryParameter(
                    "descripcion",
                    "STRING",
                    descripcion,
                ),
                bigquery.ScalarQueryParameter(
                    "proyecto_bigquery",
                    "STRING",
                    project,
                ),
                bigquery.ScalarQueryParameter(
                    "dataset_bigquery",
                    "STRING",
                    dataset,
                ),
                bigquery.ScalarQueryParameter(
                    "tabla_bigquery",
                    "STRING",
                    table,
                ),
                bigquery.ScalarQueryParameter(
                    "permite_imagenes",
                    "BOOL",
                    permite_imagenes,
                ),
                bigquery.ScalarQueryParameter(
                    "tipo_catalogo",
                    "STRING",
                    tipo_catalogo,
                ),
                bigquery.ScalarQueryParameter(
                    "modo_vigencia",
                    "STRING",
                    modo_vigencia,
                ),
                bigquery.ScalarQueryParameter(
                    "campo_nombre_imagen",
                    "STRING",
                    campo_nombre_imagen,
                ),
                bigquery.ScalarQueryParameter(
                    "ruta_imagenes",
                    "STRING",
                    folder_plan.reference if folder_plan else None,
                ),
                bigquery.ScalarQueryParameter(
                    "url_publica_imagenes",
                    "STRING",
                    folder_plan.public_url if folder_plan else None,
                ),
                bigquery.ScalarQueryParameter(
                    "creado_por",
                    "STRING",
                    user,
                ),
            ]
        )

        # CAT-LOOKUP (ADR-LK-002): con la metadata migrada, un Historico NACE protegido (controles antes de su fila). Sin migrar, el alta es la de siempre.
        born_protected = (conserva_bajas or catalog_vigencia.is_historic({"modo_vigencia": modo_vigencia})) and reference_guard.guards_active()

        if conserva_bajas:
            catalog_columns = f"{catalog_columns.rstrip()},\n            conserva_bajas\n        "
            catalog_values = f"{catalog_values.rstrip()},\n            TRUE\n        "

        if history_names:
            catalog_columns = f"{catalog_columns.rstrip()},\n            campo_fecha_inicio\n        "
            catalog_values = f"{catalog_values.rstrip()},\n            @campo_fecha_inicio\n        "
            job_config.query_parameters = [*job_config.query_parameters, bigquery.ScalarQueryParameter("campo_fecha_inicio", "STRING", history_names[0])]

        if born_protected:
            reference_guard.born_protected_controls(organization_id, catalog_id)
            catalog_columns = f"{catalog_columns.rstrip()},\n            proteccion_estado\n        "
            catalog_values = f"{catalog_values.rstrip()},\n            '{reference_guard.PROTECTED}'\n        "

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        control_insert = f"INSERT INTO `{base}.{FIELD_CONTROL_TABLE}` (catalogo_id, version, updated_at) VALUES (@catalogo_id, 0, CURRENT_TIMESTAMP())"

        try:
            # UNA transaccion: CONTROL de identidad -> COMPROBAR K1/K2/K3 -> fila de control de campos -> fila principal -> COMMIT. Si pierde la carrera, o falla algo, no queda NADA en la metadata
            # (ni siquiera la fila de control de campos, que antes podia quedar huerfana). La fila de control de campos se crea CON el catalogo y ANTES de su fila principal: nunca de forma perezosa.
            self._run_identity_transaction(
                catalog_identity.creation_script(base, control_insert, catalog_columns, catalog_values),
                job_config.query_parameters,
                recheck=precheck_conflict,
                nombre=nombre,
                table=table,
                organization_id=organization_id,
            )
        except Exception as error:
            # Compensacion: si el registro no se pudo guardar, la carpeta que creo ESTA operacion se retira solo si esta vacia (nunca una preexistente). Si perdio la carrera de identidad,
            # la carpeta puede ser la del ganador (se reutilizo): solo se retira si NINGUN catalogo la referencia.
            if folder_plan is not None and not self._folder_referenced(organization_id, folder_plan):
                catalog_folder_service.rollback(folder_plan)

            raise

        campo_nombre_imagen_creado = False
        campo_imagen_creado = False
        next_orden = 1

        try:

            if permite_imagenes and campo_nombre_imagen:
                self.create_catalog_field(
                    catalog_id=catalog_id,
                    nombre_campo=campo_nombre_imagen,
                    etiqueta="Nombre de imagen",
                    tipo="STRING",
                    obligatorio=False,
                    orden=next_orden,
                    user=user,
                    check_physical=False,          # catalogo recien creado: aun no tiene tabla fisica
                    fresh_catalog=True,            # su id aun no es conocido por nadie mas: sin escritor concurrente posible (ver create_catalog_field)
                )

                campo_nombre_imagen_creado = True
                next_orden += 1

            # Un catalogo que permite imagenes necesita un campo de tipo IMAGEN
            # (sin el, no se puede crear la tabla fisica): se crea por defecto.
            if permite_imagenes and create_image_field:
                image_field_name = (
                    "FOTO_IMAGEN" if campo_nombre_imagen == "FOTO" else "FOTO"
                )

                self.create_catalog_field(
                    catalog_id=catalog_id,
                    nombre_campo=image_field_name,
                    etiqueta="Foto",
                    tipo="IMAGEN",
                    obligatorio=False,
                    orden=next_orden,
                    user=user,
                    fresh_catalog=True,            # catalogo recien creado: sin escritor concurrente posible (ver create_catalog_field)
                )

                campo_imagen_creado = True
                next_orden += 1

            if history_names:
                self._create_history_auto_fields(catalog_id, history_names, next_orden, user)
        except Exception:
            # La fila principal ya esta confirmada pero los campos por defecto fallaron: se retira lo que ESTA operacion creo (su id nadie mas lo conoce) para no dejar un catalogo con imagenes
            # sin su campo de imagen, y despues la carpeta. Un fallo de la compensacion se registra y no oculta el error original.
            self._discard_fresh_catalog(catalog_id)

            if folder_plan is not None and not self._folder_referenced(organization_id, folder_plan):
                catalog_folder_service.rollback(folder_plan)

            raise

        return {
            "status": "ok",
            "message": "Catalogo creado correctamente",
            "catalogo_id": catalog_id,
            "tipo_catalogo": tipo_catalogo,
            "modo_vigencia": modo_vigencia,
            **({"conserva_bajas": True} if conserva_bajas else {}),
            **({"campo_fecha_inicio": history_names[0]} if history_names else {}),
            "proyecto_bigquery": project,
            "dataset_bigquery": dataset,
            "campo_nombre_imagen_creado": campo_nombre_imagen_creado,
            "campo_imagen_creado": campo_imagen_creado,
        }

    # --- Identidad unica de un catalogo (crear / reactivar): contrato en catalog_identity.py y docs/catalog-identity-uniqueness.md ---

    IDENTITY_MAX_ATTEMPTS = 6          # intentos de la transaccion cuando BigQuery la aborta por una modificacion concurrente de la tabla de control

    @staticmethod
    def _pause_before_retry(attempt: int) -> None:
        """Espera corta con jitter entre intentos (tras abortar, otra transaccion esta confirmando: no tiene sentido reintentar al instante)."""

        time.sleep(0.3 * attempt + random.uniform(0, 0.6))

    def _run_identity_transaction(
        self,
        script: str,
        query_parameters: list,
        *,
        recheck=None,
        nombre: str | None = None,
        table: str | None = None,
        organization_id: str | None = None,
    ) -> None:
        """Ejecuta un script de identidad. Errores: nuestros RAISE -> 409 estable (CatalogIdentityConflict); aborto de BigQuery por modificacion concurrente (la transaccion ya se revirtio) ->
        se vuelve a intentar un numero acotado de veces (un perdedor de una carrera de OTRA identidad si debe poder crear) y, antes de cada reintento, `recheck` (lectura barata y no
        autoritativa) corta de inmediato a quien ya sabe que su identidad esta tomada; agotados los intentos -> 409 CATALOG_CREATION_BUSY. Cualquier otro error se propaga igual que antes."""

        for attempt in range(1, self.IDENTITY_MAX_ATTEMPTS + 1):
            try:
                bigquery_service.client.query(
                    script,
                    job_config=build_job_config(OP_CATALOG_IDENTITY, query_parameters=query_parameters, kind="dml", organization_id=organization_id),
                ).result()

                return
            except GoogleAPICallError as error:
                code = catalog_identity.code_from_error(error)

                if code == catalog_identity.CODE_CONTROL_MISSING:
                    logging.getLogger(__name__).error("Falta la fila de control de identidad de catalogos (catalog_identity_control): no se creo ni reactivo nada")

                if code is not None:
                    raise catalog_identity.conflict(code, nombre, table) from error

                if not catalog_identity.is_serialization_abort(error):
                    raise

                if recheck is not None:
                    taken = recheck()

                    if taken is not None:
                        raise catalog_identity.conflict(taken, nombre, table) from error

                if attempt >= self.IDENTITY_MAX_ATTEMPTS:
                    raise catalog_identity.conflict(catalog_identity.CODE_BUSY) from error

                self._pause_before_retry(attempt)

    def _folder_referenced(self, organization_id: str, plan) -> bool:
        """True si algun catalogo de la organizacion ya apunta a la carpeta del plan (p. ej. el que gano una carrera de identidad y la reutilizo): en ese caso NO se retira."""

        try:
            for other in self._image_catalogs(organization_id):
                if other.get("ruta_imagenes") and other["ruta_imagenes"] == plan.reference:
                    return True
        except Exception:
            # Sin poder comprobarlo es mas seguro dejar la carpeta (vacia) que retirar la de otro catalogo.
            logging.getLogger(__name__).warning("No se pudo comprobar si la carpeta de imagenes esta referenciada; no se retira", exc_info=True)

            return True

        return False

    def _discard_fresh_catalog(self, catalog_id: str) -> None:
        """Compensacion de un catalogo recien creado cuyo alta de campos por defecto fallo: borra campos, fila de control y fila principal (en ese orden: la principal AL FINAL, como A-28)."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        params = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("catalog_id", "STRING", catalog_id)])

        try:
            for table in ("catalogos_campos", FIELD_CONTROL_TABLE, "catalogos"):
                bigquery_service.client.query(f"DELETE FROM `{base}.{table}` WHERE catalogo_id = @catalog_id", job_config=params).result()
        except Exception:
            logging.getLogger(__name__).error("No se pudo retirar un catalogo recien creado tras un fallo (queda para limpieza manual): %s", catalog_id, exc_info=True)

    def _image_catalogs(self, organization_id: str) -> list[dict]:
        """Catalogos de la organizacion con imagenes (activos o no: un catalogo desactivado puede reactivarse y conserva su carpeta)."""

        rows = bigquery_service.client.query(
            f"""
            SELECT catalogo_id, ruta_imagenes
            FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`
            WHERE organizacion_id = @organizacion_id
              AND permite_imagenes = TRUE
            """,
            job_config=bigquery.QueryJobConfig(
                query_parameters=[
                    bigquery.ScalarQueryParameter("organizacion_id", "STRING", organization_id),
                ]
            ),
        ).result()

        return [dict(row.items()) for row in rows]

    @staticmethod
    def _assert_image_not_required(current: dict | None, field_type: str | None, required: bool, allowed: bool = False) -> None:
        """D8: no se crea ni se activa «Obligatorio» en una imagen: ningun registro podria crearse. Lo ya configurado no se altera. `allowed`: el catalogo tiene el alta con foto (E3) y el
        campo es su unica imagen."""

        if image_integrity.activates_required_image(current, field_type, required) and not (current is not None and allowed):
            raise CatalogIntegrityRejection(400, image_integrity.MSG_IMAGE_NOT_REQUIRED, image_integrity.CODE_IMAGE_REQUIRED_UNAVAILABLE)

    @staticmethod
    def _assert_single_required_image(existing_fields, adds_image: bool) -> None:
        """D3: con la foto obligatoria el catalogo tiene una sola imagen; otra lo dejaria sin alta con foto. Solo con E3 encendida o en drenado."""

        if adds_image and image_operations.honors() and image_operations.required_image(existing_fields):
            raise CatalogIntegrityRejection(409, image_integrity.MSG_SINGLE_REQUIRED_IMAGE, image_integrity.CODE_SINGLE_REQUIRED_IMAGE)

    @invalidates_metadata
    def create_catalog_field(
        self,
        catalog_id: str,
        nombre_campo: str,
        etiqueta: str,
        tipo: str | None,
        obligatorio: bool,
        orden: int,
        user: str = "sistema",
        # False solo en catalogos recien creados (alta e importacion): sin tabla fisica no hay columna con la que chocar y se evita una consulta a BigQuery por campo.
        check_physical: bool = True,
        # Formula de un campo CALCULADO (None = campo normal, comportamiento de siempre). El tipo lo fija la formula; `obligatorio` se fuerza a False.
        calculo: dict | None = None,
        # True SOLO en los alta internos de un catalogo recien creado (creacion e importacion): su id aun no es conocido por nadie mas, asi que no hay escritor concurrente posible y se evita la
        # transaccion (~5 s por campo). Cualquier otro alta (el endpoint publico) se serializa con la fila de control.
        fresh_catalog: bool = False,
        # CAT-LOOKUP etapa 2: contrato `referencia` v1 de un campo REFERENCIA (None = campo normal). Solo por el endpoint publico, con el interruptor encendido.
        referencia=None,
        actor: dict | None = None,
    ):
        catalog = self.get_catalog(catalog_id)

        calculated = calculo is not None
        reference = None

        if referencia is not None:
            if fresh_catalog:
                raise reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.REFERENCE_FIELD_INVALID, reason="fresh_catalog")

            contract, origin_catalog, key_type = reference_guard.prepare_reference_field(catalog, referencia, tipo, calculated=calculated)
            tipo = key_type
            reference = (contract, origin_catalog, key_type)

        if calculated and not calculated_fields_enabled():
            raise CalculatedFieldRejection(400, MSG_CALCULATED_DISABLED, "calculated_disabled")

        field_type = None if calculated else str(tipo).upper()

        if not calculated and field_type not in ALLOWED_FIELD_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Tipo no soportado: {field_type}",
            )

        self._assert_image_not_required(None, field_type, obligatorio)

        # A-29: un campo NUEVO cumple la politica estricta (gramatica + no reservado); no se corrige en silencio.
        field_name = validate_new_field_name(nombre_campo)

        existing_fields = self.get_catalog_fields(catalog_id)
        self._assert_single_required_image(existing_fields, field_type == "IMAGEN")

        for existing in existing_fields:
            if canonical(existing["nombre_campo"]) == canonical(field_name):
                raise HTTPException(
                    status_code=409,
                    detail=f"Ya existe un campo con el nombre '{field_name}' en este catalogo",
                )

            if existing["orden"] == orden:
                raise HTTPException(
                    status_code=409,
                    detail=f"Ya existe un campo con el orden {orden} en este catalogo",
                )

        formula_json = None
        compiled = None

        if calculated:
            if isinstance(calculo, dict) and calculo.get("op") == calculated_fields.OP_LOOKUP:
                calculo = {**calculo, "tipo": self._lookup_source(catalog, calculo)[0]}

            compiled = self._compile_calculation(calculo, existing_fields)

            if sum(1 for existing in existing_fields if is_calculated(existing)) >= MAX_CALCULATED_FIELDS:
                raise CalculatedFieldRejection(
                    400, f"Un catalogo admite como maximo {MAX_CALCULATED_FIELDS} campos calculados.", "too_many_calculated_fields",
                )

            self._assert_declared_type_matches(tipo, compiled.output_type)

            field_type = compiled.output_type
            obligatorio = False
            formula_json = json.dumps(compiled.to_dict(), ensure_ascii=False, separators=(",", ":"))

            if check_physical:
                self._assert_no_physical_column(catalog, field_name)
        elif check_physical:
            self._assert_no_type_clash(catalog, field_name, field_type)

        if reference is not None:
            # CAT-LOOKUP: una columna heredada (p. ej. de un campo desactivado) traeria valores que nadie valido contra el origen; el campo REFERENCIA exige columna nueva.
            reference_guard.assert_name_never_used(catalog_id, field_name)
            table = self._fetch_table(self._table_ref(catalog))

            if table is not None and field_name.upper() in self._physical_types(table):
                raise reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.REFERENCE_FIELD_INVALID, reason="column_exists")

        campo_id = str(uuid.uuid4())

        # La columna `calculo` solo aparece en el INSERT de un campo calculado: crear un campo normal no la menciona (funciona igual con el esquema sin migrar).
        calculo_column = ",\n            calculo" if formula_json is not None else ""
        calculo_value = ",\n            PARSE_JSON(@calculo)" if formula_json is not None else ""

        if reference is not None:
            # Igual que `calculo`: la columna `referencia` solo aparece en el INSERT de un campo REFERENCIA (JSON como parametro de texto + PARSE_JSON).
            calculo_column += ",\n            referencia"
            calculo_value += ",\n            PARSE_JSON(@referencia)"

        query = f"""
        INSERT INTO `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos_campos`
        (
            campo_id,
            catalogo_id,
            nombre_campo,
            etiqueta,
            tipo,
            obligatorio,
            orden,
            activo,
            fecha_creacion,
            fecha_actualizacion{calculo_column}
        )
        VALUES
        (
            @campo_id,
            @catalogo_id,
            @nombre_campo,
            @etiqueta,
            @tipo,
            @obligatorio,
            @orden,
            TRUE,
            CURRENT_TIMESTAMP(),
            CURRENT_TIMESTAMP(){calculo_value}
        )
        """

        query_parameters = [
            bigquery.ScalarQueryParameter(
                "campo_id",
                "STRING",
                campo_id,
            ),
            bigquery.ScalarQueryParameter(
                "catalogo_id",
                "STRING",
                catalog_id,
            ),
            bigquery.ScalarQueryParameter(
                "nombre_campo",
                "STRING",
                field_name,
            ),
            bigquery.ScalarQueryParameter(
                "etiqueta",
                "STRING",
                etiqueta,
            ),
            bigquery.ScalarQueryParameter(
                "tipo",
                "STRING",
                field_type,
            ),
            bigquery.ScalarQueryParameter(
                "obligatorio",
                "BOOL",
                obligatorio,
            ),
            bigquery.ScalarQueryParameter(
                "orden",
                "INT64",
                orden,
            ),
        ]

        if formula_json is not None:
            # La formula ya normalizada por el motor viaja como PARAMETRO (texto) y BigQuery la convierte con PARSE_JSON: nunca se concatena al SQL.
            query_parameters.append(bigquery.ScalarQueryParameter("calculo", "STRING", formula_json))

        reference_steps = None

        if reference is not None:
            contract, origin_catalog, key_type = reference
            controls = reference_guard.ensure_reference_controls(catalog, origin_catalog, actor)
            reference_steps = reference_guard.reference_field_steps(controls, contract)
            query_parameters += reference_guard.reference_field_parameters(contract, key_type)

        if fresh_catalog:
            bigquery_service.client.query(query, job_config=bigquery.QueryJobConfig(query_parameters=query_parameters)).result()
        else:
            self._insert_field_serialized(catalog_id, query, query_parameters, calculo_column, calculo_value, reference_steps=reference_steps)

        result = {
            "status": "ok",
            "message": "Campo creado correctamente",
            "campo_id": campo_id,
        }

        if reference is not None:
            result["referencia"] = reference[0]

        if compiled is not None:
            result.update(self._calculated_summary(compiled, existing_fields))
            result["vista"] = self._auto_sync_view(catalog_id)

        return result

    # --- Estructura de campos en bloque (Fase 2, Paso D): creacion por lote y reordenamiento. Contrato y limites: docs/catalog-field-batch-and-reorder.md ---

    @staticmethod
    def _guarded_control_step(base: str) -> str:
        """Primer paso de una mutacion PROTEGIDA de un catalogo de objetivos: igual que `_control_step` pero el UPDATE solo afecta la fila si su `version` sigue siendo la que se leyo ANTES
        de evaluar `objective_integrity` (`@expected_version`). Si cambio, otra operacion estructural confirmo entretanto: la decision ya no vale y se responde FIELD_STRUCTURE_CONFLICT (409,
        nada escrito); si la fila ni siquiera existe, FIELD_CONTROL_MISSING. Es la MISMA fila de control (no hay una segunda estrategia de bloqueo): solo agrega la comparacion de version."""

        return f"""
          UPDATE `{base}.{FIELD_CONTROL_TABLE}` SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE catalogo_id = @catalogo_id AND version = @expected_version;

          IF @@row_count != 1 THEN
            IF EXISTS (SELECT 1 FROM `{base}.{FIELD_CONTROL_TABLE}` WHERE catalogo_id = @catalogo_id) THEN
              RAISE USING MESSAGE = '{FIELD_STRUCTURE_CONFLICT_MARK}';
            END IF;

            RAISE USING MESSAGE = '{FIELD_CONTROL_MISSING_MARK}';
          END IF;
"""

    def _control_version(self, catalog_id: str) -> int:
        """Version actual de la fila de control del catalogo (lectura SIN cache). Se lee ANTES de leer los campos y de evaluar la integridad: la mutacion posterior exige que siga igual
        (`_guarded_control_step`). Sin fila de control: FIELD_STRUCTURE_CONTROL_MISSING (500), igual que las altas; no se crea de forma perezosa."""

        rows = list(
            bigquery_service.client.query(
                f"SELECT version FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{FIELD_CONTROL_TABLE}` WHERE catalogo_id = @catalogo_id LIMIT 1",
                job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id)]),
            ).result()
        )

        if not rows:
            logging.getLogger(__name__).error("Catalogo sin fila de control de estructura de campos: no se modifico nada")

            raise field_structure.FieldStructureRejection([
                field_structure.FieldIssue(field_structure.FIELD_STRUCTURE_CONTROL_MISSING, field_structure.MSG_STRUCTURE_CONTROL_MISSING, status=500),
            ])

        return int(rows[0]["version"])

    def _fields_fresh(self, catalog_id: str) -> list[dict]:
        """Campos ACTIVOS leidos de BigQuery SIN pasar por el cache de metadatos (la decision de integridad no puede basarse en una lectura de hasta 30 s)."""

        method = self.get_catalog_fields
        raw = getattr(getattr(method, "__func__", None), "__wrapped__", None)

        return raw(self, catalog_id) if raw is not None else method(catalog_id)

    @staticmethod
    def _control_step(base: str) -> str:
        """Primer paso de TODA transaccion que inserta campos: un UPDATE de la fila de control del catalogo (una fila REAL; `DELETE ... WHERE FALSE` o un INSERT no sirven porque no modifican filas
        existentes y BigQuery no los detecta como conflicto). Si otra transaccion modifico la tabla de control despues de que esta empezara, o la esta modificando ahora, BigQuery aborta ESTA
        transaccion (409): una transaccion con una instantanea anterior nunca puede continuar en silencio. Si la fila no existe (@@row_count != 1) NO se inserta nada: estado de reparacion."""

        return f"""
          UPDATE `{base}.{FIELD_CONTROL_TABLE}` SET version = version + 1, updated_at = CURRENT_TIMESTAMP() WHERE catalogo_id = @catalogo_id;

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{FIELD_CONTROL_MISSING_MARK}';
          END IF;
"""

    def _run_structure_transaction(self, query: str, query_parameters: list, catalog_id: str, marks: dict | None = None) -> None:
        """Ejecuta un script de alta de campos (transaccion con fila de control). Sin reintentos: un conflicto se informa como 409 FIELD_STRUCTURE_CONFLICT con la transaccion ya revertida, y una
        fila de control ausente como FIELD_STRUCTURE_CONTROL_MISSING (500, nada escrito). Cualquier otro error de BigQuery se propaga tal cual."""

        try:
            bigquery_service.client.query(
                query,
                job_config=build_job_config(OP_FIELD_BATCH, query_parameters=query_parameters, kind="dml", catalog_id=catalog_id),
                # Con controles de referencias la libreria no reenvia el script ante errores ambiguos (las demas estructuras conservan su comportamiento).
                **({"job_retry": None} if "ref_ctl_" in query else {}),
            ).result()
        except GoogleAPICallError as error:
            # CAT-LOOKUP etapa 2: un RAISE de referencias (o su control ausente) es un rechazo estable; nada se escribio.
            rejection = reference_guard.rejection_from_error(error, query, catalog_id) if not reference_guard.rc.is_serialization_abort(error) else None

            if rejection is not None:
                raise rejection from error

            # Marcas propias de quien llama (p. ej. el PUT de un campo): un conflicto LOGICO (orden ocupado, campo inexistente) no es un conflicto de infraestructura.
            for mark, build in (marks or {}).items():
                if mark.lower() in str(error).lower():
                    raise build() from error

            if FIELD_ORDER_CONFLICT_MARK.lower() in str(error).lower():
                # Solo el script del reorden puede producirlo: `expected` quedo desactualizado (la guarda del UPDATE no actualizo lo esperado). Nada se escribio.
                raise field_structure.FieldStructureRejection([
                    field_structure.FieldIssue(field_structure.FIELD_ORDER_CONFLICT, field_structure.MSG_ORDER_CONFLICT, status=409),
                ]) from error

            if FIELD_CONTROL_MISSING_MARK.lower() in str(error).lower():
                logging.getLogger(__name__).error("Catalogo sin fila de control de estructura de campos: no se inserto nada")

                raise field_structure.FieldStructureRejection([
                    field_structure.FieldIssue(field_structure.FIELD_STRUCTURE_CONTROL_MISSING, field_structure.MSG_STRUCTURE_CONTROL_MISSING, status=500),
                ]) from error

            if self._is_structure_conflict(error):
                conflict = field_structure.FieldStructureRejection([
                    field_structure.FieldIssue(field_structure.FIELD_STRUCTURE_CONFLICT, field_structure.MSG_STRUCTURE_CONFLICT, status=409),
                ])
                # Distingue el aborto por concurrencia (reintentable por quien llama) del nombre/orden ocupado (marca propia, definitivo).
                conflict.concurrency_abort = reference_guard.rc.is_serialization_abort(error) and FIELD_STRUCTURE_CONFLICT_MARK.lower() not in str(error).lower()

                raise conflict from error

            raise

    def _insert_field_serialized(self, catalog_id: str, insert_sql: str, insert_parameters: list, calculo_column: str, calculo_value: str,
                                 reference_steps: tuple[str, list] | None = None) -> None:
        """Alta INDIVIDUAL de un campo con la misma exclusion que el lote: CONTROL -> COMPROBAR (nombre/orden activos, ya con el control) -> INSERT -> COMMIT.
        Campo REFERENCIA (CAT-LOOKUP etapa 2): ANTES, los controles de referencias (organizacion -> catalogos ascendentes) y sus comprobaciones (incluido el ciclo); reintento acotado."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        script = f"""
          BEGIN TRANSACTION;
{reference_steps[0] if reference_steps is not None else ''}
{self._control_step(base)}
          IF (
            SELECT COUNT(*) FROM `{base}.catalogos_campos` c
            WHERE c.catalogo_id = @catalogo_id AND c.activo = TRUE
              AND (UPPER(c.nombre_campo) = UPPER(@nombre_campo) OR c.orden = @orden)
          ) > 0 THEN
            RAISE USING MESSAGE = '{FIELD_STRUCTURE_CONFLICT_MARK}';
          END IF;

          {insert_sql.strip()};

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{FIELD_BATCH_ROWS_MARK}';
          END IF;

          COMMIT TRANSACTION;
        """

        if reference_steps is None:
            self._run_structure_transaction(script, insert_parameters, catalog_id)

            return

        for attempt in range(1, reference_guard.rc.MAX_ATTEMPTS + 1):
            try:
                self._run_structure_transaction(script, list(insert_parameters) + list(reference_steps[1]), catalog_id)

                return
            except field_structure.FieldStructureRejection as rejection:
                # Un aborto por concurrencia (otra configuracion con los mismos controles) se reintenta: maximo 3 reintentos con espera aleatoria, despues 409 CATALOG_BUSY.
                # Un nombre u orden ya ocupado (marca propia, comprobado con el control) NO es un aborto y se informa de inmediato. Nada se escribio en ningun intento.
                if not getattr(rejection, "concurrency_abort", False):
                    raise

                if attempt >= reference_guard.rc.MAX_ATTEMPTS:
                    raise reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.CATALOG_BUSY) from rejection

                reference_guard.rc.pause_before_retry(attempt)

    @staticmethod
    def _view_status(vista: dict | None, calculated_involved: bool) -> dict:
        """Estado de la vista `__calc` para la respuesta, a partir de lo que devuelve `_auto_sync_view`. `pending` = la metadata ya esta confirmada pero la vista no esta al dia
        (sin tabla fisica todavia, o la sincronizacion fallo): las lecturas responden 409 hasta 'Actualizar tabla', el mecanismo de siempre."""

        if not calculated_involved or vista is None:
            return {"status": "not_required"}

        action = vista.get("action")

        if action == "pending":
            return {"status": "pending", "reason": vista.get("reason") or "table_missing"}

        if action == "failed":
            return {"status": "pending", "reason": "sync_failed"}

        return {"status": "ready"}

    @staticmethod
    def _is_structure_conflict(error: Exception) -> bool:
        """Error de BigQuery que significa «otra operacion modifico la estructura / esta modificando la tabla»: nuestro propio RAISE (conflicto o filas inesperadas), el aborto por
        actualizacion concurrente de una transaccion o la cola de DML saturada. Todos dejan la transaccion revertida (nada escrito) y se informan como 409."""

        text = str(error).lower()

        if FIELD_BATCH_ROWS_MARK.lower() in text:
            logging.getLogger(__name__).error("Insercion de campos por lote con un numero de filas inesperado (transaccion revertida)")

            return True

        return any(marker in text for marker in (FIELD_STRUCTURE_CONFLICT_MARK.lower(), "concurrent update against table", "could not serialize access to table", "transaction is aborted", "too many dml statements outstanding"))

    def _batch_physical_issues(self, catalog: dict, planned: list) -> list:
        """Choques con la tabla fisica (una sola lectura): una columna existente con otro tipo (campo normal) o con ese nombre (campo calculado). Mismas reglas que el alta individual."""

        bq_table = self._fetch_table(self._table_ref(catalog))

        if bq_table is None or not self._is_managed(bq_table, catalog):
            return []

        physical = self._physical_types(bq_table)
        issues = []

        for item in planned:
            actual = physical.get(item.nombre_campo.upper())

            if actual is None:
                continue

            if item.calculado:
                issues.append(field_structure.FieldIssue(
                    field_structure.FIELD_COLUMN_CONFLICT, "La tabla fisica ya tiene una columna con ese nombre: elija otro nombre para el campo calculado.",
                    status=409, client_id=item.client_id, field="nombre_campo",
                ))
            elif actual != sql_type(item.tipo):
                issues.append(field_structure.FieldIssue(
                    field_structure.FIELD_COLUMN_CONFLICT, MSG_TYPE_CLASH, status=409, client_id=item.client_id, field="nombre_campo",
                ))

        return issues

    @invalidates_metadata
    def create_catalog_fields_batch(self, catalog_id: str, body) -> dict:
        """Crea varios campos en UNA operacion: todo el lote o nada. Se valida el lote completo (y se devuelven todos los problemas) ANTES de escribir. La escritura es una transaccion
        multi-sentencia de BigQuery que primero modifica la FILA DE CONTROL del catalogo (`catalog_field_structure_control`), luego vuelve a COMPROBAR conflictos de nombre u orden y por
        ultimo INSERTA el lote completo. El alta individual usa EXACTAMENTE la misma exclusion. Si otra transaccion modifica o modifico la tabla de control, esta se aborta; no se reintenta:
        se responde FIELD_STRUCTURE_CONFLICT (409) con la transaccion ya revertida. La vista `__calc` no forma parte de la transaccion: si falla, la metadata se conserva y la respuesta
        indica `view.status = "pending"`."""

        catalog = self.get_catalog(catalog_id)
        existing_fields = self.get_catalog_fields(catalog_id)

        planned = field_structure.plan_batch(
            body, existing_fields, calculated_enabled=calculated_fields_enabled(), max_calculated=MAX_CALCULATED_FIELDS,
        )

        self._assert_single_required_image(existing_fields, any(item.tipo == "IMAGEN" for item in planned))
        physical_issues = self._batch_physical_issues(catalog, planned)

        if physical_issues:
            raise field_structure.FieldStructureRejection(physical_issues)

        with_calculo = any(item.calculado for item in planned)
        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        calculo_column = ", calculo" if with_calculo else ""
        calculo_value = ", IF(r.calculo IS NULL, NULL, PARSE_JSON(r.calculo))" if with_calculo else ""

        # TRANSACCION multi-sentencia (un solo job de script). Un `INSERT ... WHERE NOT EXISTS` NO basta (los INSERT concurrentes no entran en conflicto) y tampoco `DELETE ... WHERE FALSE`
        # (no modifica filas: la prueba DEV mostro que dos lotes confirmaban el mismo nombre). Orden OBLIGATORIO: CONTROL -> COMPROBAR -> INSERTAR -> COMMIT. El UPDATE de una fila REAL de
        # `catalog_field_structure_control` aborta la transaccion si otra modifico esa tabla despues de que esta empezara (instantanea antigua) o la esta modificando ahora. Cualquier fallo
        # (incluidos los RAISE) revierte la transaccion automaticamente: no se usa un manejador EXCEPTION para no enmascarar el error original.
        query = f"""
          BEGIN TRANSACTION;

          -- 1) CONTROL: UPDATE de la fila del catalogo (exige exactamente una fila).
          {self._control_step(base).strip()}

          -- 2) COMPROBACION, ya con el control: ningun campo ACTIVO con el mismo nombre u orden.
          IF (
            SELECT COUNT(*)
            FROM `{base}.catalogos_campos` c, UNNEST(@rows) AS x
            WHERE c.catalogo_id = @catalogo_id
              AND c.activo = TRUE
              AND (UPPER(c.nombre_campo) = UPPER(x.nombre_campo) OR c.orden = x.orden)
          ) > 0 THEN
            RAISE USING MESSAGE = '{FIELD_STRUCTURE_CONFLICT_MARK}';
          END IF;

          -- 3) INSERCION de todo el lote.
          INSERT INTO `{base}.catalogos_campos`
          (
            campo_id, catalogo_id, nombre_campo, etiqueta, tipo, obligatorio, orden, activo,
            fecha_creacion, fecha_actualizacion{calculo_column}
          )
          SELECT
            r.campo_id, @catalogo_id, r.nombre_campo, r.etiqueta, r.tipo, r.obligatorio, r.orden, TRUE,
            CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP(){calculo_value}
          FROM UNNEST(@rows) AS r;

          IF @@row_count != @total THEN
            RAISE USING MESSAGE = '{FIELD_BATCH_ROWS_MARK}';
          END IF;

          COMMIT TRANSACTION;
        """

        def row_parameter(item) -> bigquery.StructQueryParameter:
            parameters = [
                bigquery.ScalarQueryParameter("campo_id", "STRING", item.campo_id),
                bigquery.ScalarQueryParameter("nombre_campo", "STRING", item.nombre_campo),
                bigquery.ScalarQueryParameter("etiqueta", "STRING", item.etiqueta),
                bigquery.ScalarQueryParameter("tipo", "STRING", item.tipo),
                bigquery.ScalarQueryParameter("obligatorio", "BOOL", item.obligatorio),
                bigquery.ScalarQueryParameter("orden", "INT64", item.orden),
            ]

            if with_calculo:
                parameters.append(bigquery.ScalarQueryParameter("calculo", "STRING", item.calculo_json))

            return bigquery.StructQueryParameter(None, *parameters)

        # Un conflicto NO se oculta ni se reintenta a ciegas: la transaccion ya se revirtio (no se creo ningun campo) y el cliente recibe un 409 estable (FIELD_STRUCTURE_CONFLICT).
        self._run_structure_transaction(
            query,
            [
                bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id),
                bigquery.ScalarQueryParameter("total", "INT64", len(planned)),
                bigquery.ArrayQueryParameter("rows", "STRUCT", [row_parameter(item) for item in planned]),
            ],
            catalog_id,
        )

        vista = self._auto_sync_view(catalog_id) if with_calculo else None

        return {
            "status": "created",
            "batch_id": str(uuid.uuid4()),
            "count": len(planned),
            "fields": [
                {
                    "client_id": item.client_id, "campo_id": item.campo_id, "nombre_campo": item.nombre_campo, "orden": item.orden,
                    "tipo": item.tipo, "calculado": item.calculado, "status": "created",
                }
                for item in planned
            ],
            "view": self._view_status(vista, with_calculo),
            **self._batch_objective_requirements(catalog, existing_fields, planned),
        }

    @staticmethod
    def _batch_objective_requirements(catalog: dict, existing_fields: list[dict], planned: list) -> dict:
        """Solo catalogos de OBJETIVOS: estado FINAL de los requisitos (existentes + lote), informativo. Un lote solo agrega campos: nunca empeora los requisitos ni se rechaza porque el
        catalogo siga incompleto (D3: se configura de forma incremental); la validacion fuerte ocurre al crear o actualizar la tabla. Un catalogo normal no agrega ninguna clave."""

        if not objective_rules.applies(catalog):
            return {}

        created = [{"campo_id": item.campo_id, "tipo": item.tipo, "calculado": item.calculado, "activo": True} for item in planned]

        return {"objective_requirements": objective_rules.summary(list(existing_fields) + created)}

    def _classify_unknown_fields(self, catalog_id: str, unknown: list[str]) -> list:
        """Un campo que no esta entre los ACTIVOS del catalogo: pertenece a OTRO catalogo (FIELD_CATALOG_MISMATCH, 400) o no existe / esta inactivo aqui (FIELD_NOT_FOUND, 404)."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        rows = bigquery_service.client.query(
            f"SELECT campo_id, catalogo_id FROM `{base}.catalogos_campos` WHERE campo_id IN UNNEST(@ids)",
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("ids", "STRING", unknown)]),
        ).result()
        owner = {str(row["campo_id"]): str(row["catalogo_id"]) for row in (dict(item.items()) for item in rows)}
        issues = []

        for campo_id in unknown:
            if campo_id in owner and owner[campo_id] != str(catalog_id):
                issues.append(field_structure.FieldIssue(
                    field_structure.FIELD_CATALOG_MISMATCH, "El campo no pertenece a este catalogo.", status=400, field="fields", campo_id=campo_id,
                ))
            else:
                issues.append(field_structure.FieldIssue(
                    field_structure.FIELD_NOT_FOUND, "El campo no existe o esta inactivo en este catalogo.", status=404, field="fields", campo_id=campo_id,
                ))

        return issues

    @invalidates_metadata
    def reorder_catalog_fields(self, catalog_id: str, body) -> dict:
        """Aplica un orden nuevo a TODOS los campos activos del catalogo, como conjunto y con control de concurrencia optimista: `expected` es el orden que el cliente vio y debe
        coincidir con el actual; `fields` es el orden que quiere guardar (permutacion exacta 1..n). La comprobacion previa da errores claros y la escritura se defiende sola: una unica
        sentencia UPDATE cuya guarda exige, en la misma instantanea que lee, que el conjunto activo y sus ordenes sean exactamente los esperados; si no, no actualiza NINGUNA fila
        (FIELD_ORDER_CONFLICT). Sin swaps ni PUT individuales: el estado final se escribe de una vez."""

        request = field_structure.parse_reorder(body)
        self.get_catalog(catalog_id)
        active = self.get_catalog_fields(catalog_id)

        unknown = field_structure.check_order_against_catalog(request, active)

        if unknown:
            raise field_structure.FieldStructureRejection(self._classify_unknown_fields(catalog_id, unknown))

        current = {str(item["campo_id"]): item["orden"] for item in active}
        moved = sorted((campo_id for campo_id, orden in request.new.items() if current[campo_id] != orden), key=lambda campo_id: current[campo_id])
        result = {
            "status": "ok",
            "count": len(request.new),
            "moved": len(moved),
            "fields": [{"campo_id": campo_id, "orden": orden} for campo_id, orden in sorted(request.new.items(), key=lambda pair: pair[1])],
            # Solo para la auditoria (la ruta lo retira de la respuesta): que campos cambiaron de posicion, de donde y a donde.
            "audit": {"moved_ids": moved, "from_positions": [current[campo_id] for campo_id in moved], "to_positions": [request.new[campo_id] for campo_id in moved]},
        }

        if not moved:
            # Mismo orden que ya tiene: idempotente, no se escribe nada.
            result["view"] = self._view_status(None, False)

            return result

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"

        # TRANSACCION con la MISMA fila de control que las altas de campos: CONTROL -> UPDATE con guardas -> verificar filas -> COMMIT. Sin el control, un alta confirmada entre el BEGIN y
        # el UPDATE no abortaba nada y podia dejar dos campos activos con el mismo `orden` (defecto medido en DEV). Las guardas del UPDATE se CONSERVAN: el control serializa las mutaciones
        # de estructura; `expected` protege contra una pantalla desactualizada. Ambos resuelven problemas distintos.
        query = f"""
          BEGIN TRANSACTION;

          -- 1) CONTROL: UPDATE de la fila del catalogo (exige exactamente una fila).
          {self._control_step(base).strip()}

          -- 2) REORDEN: una sola sentencia con guardas (conjunto activo y ordenes esperados), sobre la instantanea posterior al control.
          UPDATE `{base}.catalogos_campos` t
          SET orden = m.orden_nuevo, fecha_actualizacion = CURRENT_TIMESTAMP()
          FROM UNNEST(@pairs) AS m
          WHERE t.catalogo_id = @catalogo_id
            AND t.activo = TRUE
            AND t.campo_id = m.campo_id
            AND t.orden <> m.orden_nuevo
            AND (
              SELECT COUNT(*) FROM `{base}.catalogos_campos` a
              WHERE a.catalogo_id = @catalogo_id AND a.activo = TRUE
            ) = @total
            AND (
              SELECT COUNT(*) FROM `{base}.catalogos_campos` a
              JOIN UNNEST(@pairs) AS p ON p.campo_id = a.campo_id
              WHERE a.catalogo_id = @catalogo_id AND a.activo = TRUE AND a.orden = p.orden_esperado
            ) = @total;

          -- 3) Solo se actualizan los campos que cambian de posicion (`t.orden <> m.orden_nuevo`): la cifra esperada es exacta. Distinta (0 = la guarda detecto un cambio) => se revierte todo.
          IF @@row_count != @moved THEN
            RAISE USING MESSAGE = '{FIELD_ORDER_CONFLICT_MARK}';
          END IF;

          COMMIT TRANSACTION;
        """
        pairs = [
            bigquery.StructQueryParameter(
                None,
                bigquery.ScalarQueryParameter("campo_id", "STRING", campo_id),
                bigquery.ScalarQueryParameter("orden_esperado", "INT64", request.expected[campo_id]),
                bigquery.ScalarQueryParameter("orden_nuevo", "INT64", orden),
            )
            for campo_id, orden in request.new.items()
        ]

        self._run_structure_transaction(
            query,
            [
                bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id),
                bigquery.ScalarQueryParameter("total", "INT64", len(request.new)),
                bigquery.ScalarQueryParameter("moved", "INT64", len(moved)),
                bigquery.ArrayQueryParameter("pairs", "STRUCT", pairs),
            ],
            catalog_id,
        )

        sync: dict = {}
        self._sync_view_after_normal_field_change(catalog_id, active, sync)
        result["view"] = self._view_status(sync.get("vista"), "vista" in sync or any(is_calculated(f) for f in active))

        return result

    # --- Campos calculados: validacion e integridad (el motor de formulas esta en calculated_fields.py) ---

    @staticmethod
    def _compile_calculation(calculo, fields: list[dict]):
        """Formula validada contra los campos del catalogo; un error del motor se convierte en un rechazo 400 del servicio."""

        try:
            return calculated_fields.validate_formula(calculo, fields)
        except calculated_fields.CalculatedFieldValidationError as error:
            raise CalculatedFieldRejection(400, str(error), error.code) from error

    def _lookup_source(self, catalog: dict, calculo) -> tuple[str, calculated_view.LookupSource]:
        """(tipo del campo traido, origen) de un cruce. Es la UNICA puerta por la que otro catalogo entra a una vista: misma organizacion, catalogo normal y dos campos
        activos con columna propia. Lo que mande el cliente como tipo no cuenta."""

        def reject(message: str):
            raise CalculatedFieldRejection(400, message, "lookup_invalid")

        source = calculo.get("origen") if isinstance(calculo, dict) else None

        if not isinstance(source, dict):
            reject("El cruce requiere el catálogo de origen, el campo con el que se compara y el campo que se trae.")

        try:
            origin = self.get_catalog(str(source.get("catalogo_id")))
        except HTTPException:
            origin = None

        if origin is None or origin.get("organizacion_id") != catalog.get("organizacion_id") or origin["catalogo_id"] == catalog["catalogo_id"]:
            reject("El catálogo de origen debe ser otro catálogo de la misma organización.")

        if catalog_vigencia.is_historic(origin):
            reject("Todavía no se puede cruzar contra un catálogo con historial por vigencia.")

        fields = {field["campo_id"]: field for field in self.get_catalog_fields(origin["catalogo_id"])}

        def column_of(key: str, allowed) -> dict:
            field = fields.get(source.get(key))

            if field is None or not field.get("activo", True) or is_calculated(field) or field.get("es_referencia") is True or str(field["tipo"]).upper() not in allowed:
                reject("El campo elegido del catálogo de origen no se puede usar en un cruce.")

            return field

        key_field = column_of("llave_id", calculated_fields.LOOKUP_MATCH_TYPES)
        value_field = column_of("valor_id", calculated_fields.LOOKUP_VALUE_TYPES)
        value_type = str(value_field["tipo"]).upper()
        table_ref = ".".join(self.validate_identifier(origin[part]) for part in ("proyecto_bigquery", "dataset_bigquery", "tabla_bigquery"))

        return value_type, calculated_view.LookupSource(
            table_ref, key_field["nombre_campo"], value_field["nombre_campo"], value_type, origin.get("conserva_bajas") is True,
        )

    def _assert_not_looked_up(self, catalog_id: str) -> None:
        """409 si otro catalogo cruza datos contra este: eliminarlo dejaria su tabla sin poder leerse."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        query = f"""
        SELECT COUNT(*) AS total
        FROM `{base}.catalogos_campos`
        WHERE activo = TRUE AND catalogo_id != @catalogo_id AND JSON_VALUE(calculo, '$.origen.catalogo_id') = @catalogo_id
        """
        config = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id)])

        if any(dict(row.items())["total"] for row in bigquery_service.client.query(query, job_config=config).result()):
            raise HTTPException(status_code=409, detail="Otro catálogo trae datos de este con un campo de referencia: quita antes ese campo.")

    @staticmethod
    def _assert_declared_type_matches(declared, inferred: str) -> None:
        """El tipo de un campo calculado lo decide la formula; si el cliente manda otro, 400 (no se ignora en silencio)."""

        if declared not in (None, "") and str(declared).upper() != inferred:
            raise CalculatedFieldRejection(
                400, f"El tipo de un campo calculado lo determina su formula ({inferred}), no puede ser {str(declared).upper()}.", "type_mismatch",
            )

    @staticmethod
    def _calculated_summary(compiled, fields: list[dict]) -> dict:
        """Metadata segura de un campo calculado (para la respuesta y la auditoria): operacion y NOMBRES de las dependencias; nada de datos ni SQL."""

        names = {field["campo_id"]: field["nombre_campo"] for field in fields}

        return {
            "calculado": True,
            "tipo": compiled.output_type,
            "operacion": compiled.formula.op,
            "dependencias": [names[campo_id] for campo_id in compiled.dependencies],
        }

    @staticmethod
    def _calculated_dependents(fields: list[dict], campo_id: str) -> list[dict]:
        """Campos calculados activos cuya formula referencia `campo_id`."""

        dependents = []

        for field in fields:
            if not is_calculated(field) or not field.get("activo", True):
                continue

            try:
                dependencies = calculated_fields.extract_dependencies(field["calculo"])
            except calculated_fields.CalculatedFieldValidationError:
                continue

            if campo_id in dependencies:
                dependents.append(field)

        return dependents

    def _assert_no_physical_column(self, catalog: dict, field_name: str) -> None:
        """Un campo calculado no puede llamarse como una columna que ya existe en la tabla fisica (p. ej. la de un campo desactivado): la vista tendria dos columnas iguales."""

        bq_table = self._fetch_table(self._table_ref(catalog))

        if bq_table is None or not self._is_managed(bq_table, catalog):
            return

        if field_name.upper() in self._physical_types(bq_table):
            raise CalculatedFieldRejection(
                409, "La tabla fisica ya tiene una columna con ese nombre: elija otro nombre para el campo calculado.", "physical_column_clash",
            )

    # --- Vista logica `<tabla>__calc` (fase 3). El DDL y la firma los arma calculated_view (puro); aqui se decide cuando crear, reemplazar, eliminar o servir lecturas desde ella. ---

    def _view_ref(self, catalog: dict) -> str:
        return calculated_view.view_ref(
            self.validate_identifier(catalog["proyecto_bigquery"]),
            self.validate_identifier(catalog["dataset_bigquery"]),
            self.validate_identifier(catalog["tabla_bigquery"]),
        )

    def _view_plan(self, catalog: dict, fields: list[dict], physical_table):
        """Plan de la vista con las columnas fisicas REALES de la tabla; un problema (formula, dependencia sin columna) es un 409 funcional."""

        try:
            return calculated_view.build_view_plan(
                self.validate_identifier(catalog["proyecto_bigquery"]),
                self.validate_identifier(catalog["dataset_bigquery"]),
                self.validate_identifier(catalog["tabla_bigquery"]),
                fields,
                [column.name for column in physical_table.schema],
                ownership_labels(catalog["catalogo_id"]),
                technical_columns=temporal_versions.TECHNICAL_COLUMNS if catalog_vigencia.is_historic(catalog) else RETENTION_COLUMNS,
                lookups={
                    field["campo_id"]: self._lookup_source(catalog, field["calculo"])[1]
                    for field in fields
                    if field.get("activo", True) and is_calculated(field) and field["calculo"].get("op") == calculated_fields.OP_LOOKUP
                },
            )
        except calculated_view.CalculatedViewError as error:
            raise CalculatedFieldRejection(409, str(error), error.code) from error

    def view_status(self, catalog: dict, fields: list[dict], physical_table, fetch_view=None) -> dict:
        """Estado de la vista `__calc` frente a la metadata actual: requerida / existe / sincronizada / pendiente. Consulta BigQuery (sin cache). `physical_table` puede ser None.
        `fetch_view` (PERF-3, opcional): devuelve la vista ya pedida; sin ella se lee aqui."""

        calculated = [field for field in fields if is_calculated(field) and field.get("activo", True)]
        existing = fetch_view() if fetch_view is not None else self._fetch_table(self._view_ref(catalog))
        owned = existing is not None and calculated_view.is_owned_view(existing, catalog["catalogo_id"])

        if existing is not None and not owned:
            # El nombre lo ocupa un objeto ajeno: nunca se reemplaza ni se elimina.
            return {"view_required": bool(calculated), "view_exists": True, "view_synced": False, "view_pending": True, "view_blocked": True}

        if not calculated:
            return {"view_required": False, "view_exists": existing is not None, "view_synced": existing is None, "view_pending": existing is not None}

        synced = False

        if existing is not None and physical_table is not None:
            try:
                synced = calculated_view.view_signature(existing) == self._view_plan(catalog, fields, physical_table).signature
            except CalculatedFieldRejection:
                synced = False

        return {"view_required": True, "view_exists": existing is not None, "view_synced": synced, "view_pending": not synced}

    @invalidates_metadata
    def sync_calculated_view(self, catalog_id: str) -> dict:
        """Crea, reemplaza o elimina la vista `__calc` para que coincida con la metadata. Solo con la bandera encendida (apagada: no hace nada).

        - Sin campos calculados activos: elimina la vista SI es de este catalogo; no deja vistas huerfanas.
        - Con campos calculados: requiere la tabla fisica administrada y sincronizada; reemplaza solo una vista propia (o la crea). Un objeto ajeno con ese nombre -> 409.
        - Idempotente: si la firma coincide no ejecuta nada."""

        if not calculated_fields_enabled():
            return {"action": "disabled"}

        metadata_cache.clear()
        catalog = self.get_catalog(catalog_id)
        fields = self.get_catalog_fields(catalog_id)
        calculated = [field for field in fields if is_calculated(field)]
        view_ref = self._view_ref(catalog)
        existing = self._fetch_table(view_ref)

        if existing is not None and not calculated_view.is_owned_view(existing, catalog["catalogo_id"]):
            if not calculated:
                return {"action": "none", "view": view_ref}

            raise CalculatedFieldRejection(
                409, "Ya existe un objeto con el nombre de la vista de campos calculados y no es de este catalogo.", "view_name_taken",
            )

        if not calculated:
            if existing is None:
                return {"action": "none", "view": view_ref}

            bigquery_service.client.delete_table(view_ref, not_found_ok=True)

            return {"action": "dropped", "view": view_ref}

        physical = self._fetch_table(self._table_ref(catalog))

        if physical is None:
            raise CalculatedFieldRejection(409, "Cree la tabla fisica antes de la vista de campos calculados.", "table_missing")

        if not self._is_managed(physical, catalog):
            raise UnmanagedTableError()

        plan = self._view_plan(catalog, fields, physical)

        if existing is not None and calculated_view.view_signature(existing) == plan.signature:
            return {"action": "unchanged", "view": view_ref}

        bigquery_service.execute_query(plan.ddl)

        return {"action": "updated" if existing is not None else "created", "view": view_ref, "columns": list(plan.columns)}

    def _auto_sync_view(self, catalog_id: str) -> dict | None:
        """Tras cambiar un campo calculado: regenera la vista si ya hay tabla fisica. Un fallo NO deshace el cambio de metadata: las lecturas devuelven 409 (vista
        desactualizada) hasta que 'Actualizar tabla' la regenere, nunca valores calculados con una formula vieja."""

        referenced = self._reference_view_involved(catalog_id)

        if not calculated_fields_enabled() and not referenced:
            return None

        metadata_cache.clear()

        try:
            catalog = self.get_catalog(catalog_id)

            if self._fetch_table(self._table_ref(catalog)) is None:
                return {"action": "pending", "reason": "table_missing"}

            result = self.sync_calculated_view(catalog_id)

            if referenced:
                result["reference_view"] = self.sync_reference_view(catalog_id)

            # Catalogo historico: `__actual` se construye sobre `__calc` si existe; se regenera para no dejarlo apuntando a un esquema obsoleto.
            if catalog_vigencia.is_historic(catalog):
                result["actual_view"] = self.sync_actual_view(catalog_id)

            return result
        except HTTPException as error:
            return {"action": "failed", "status": error.status_code}
        except Exception:                                     # noqa: BLE001 - la metadata ya se guardo; el error se registra sin datos
            logging.getLogger(__name__).error("No se pudo sincronizar la vista de campos calculados", exc_info=True)

            return {"action": "failed"}

    def _assert_view_fresh(self, catalog: dict, fields: list[dict], table_ref: str) -> None:
        """La vista debe existir, ser de este catalogo y coincidir con la metadata actual; si no, 409. El resultado positivo se reutiliza hasta 30 s."""

        view_ref = self._view_ref(catalog)
        key = ("view_fresh", view_ref, str(catalog["catalogo_id"]).strip().lower())
        hit, _ = metadata_cache.get(key)

        if hit:
            return

        view = self._fetch_table(view_ref)
        physical = self._fetch_table(table_ref)

        if view is None or physical is None or not calculated_view.is_owned_view(view, catalog["catalogo_id"]):
            raise CalculatedViewStaleError()

        try:
            expected = self._view_plan(catalog, fields, physical).signature
        except CalculatedFieldRejection:
            raise CalculatedViewStaleError()

        if calculated_view.view_signature(view) != expected:
            raise CalculatedViewStaleError()

        metadata_cache.set(key, True)

    @staticmethod
    def _status_predicate(catalog: dict, estado) -> str | None:
        """Predicado de estado de un Normal con «conservar bajas»: `activos` (por omision), `inactivos` o `todos`. Otro catalogo: None (el parametro se valida igual). Texto fijo del servidor."""

        if estado not in (None, "activos", "inactivos", "todos"):
            raise HTTPException(status_code=400, detail="estado debe ser «activos», «inactivos» o «todos».")

        if not catalog.get("conserva_bajas") or catalog_vigencia.is_historic(catalog) or estado == "todos":
            return None

        return "`_activo` = FALSE" if estado == "inactivos" else "COALESCE(`_activo`, TRUE)"

    @staticmethod
    def _combine(where: str | None, extra: str | None) -> str | None:
        if where and extra:
            return f"({where}) AND ({extra})"

        return where or extra

    def _scoped_where(self, condition, state: str | None) -> str:
        if not state:
            return where_clause(condition)

        return f"WHERE ({state}) AND ({condition.sql})" if condition else f"WHERE {state}"

    @staticmethod
    def _vigencia_scope(catalog: dict, vigencia) -> str | None:
        """Alcance de una LECTURA de registros de un catalogo historico: `actual` (por omision; versiones en vigor hoy) o `todos` (todas las versiones). Catalogo normal: siempre None
        (comportamiento de siempre). Un valor distinto es 400."""

        if not catalog_vigencia.is_historic(catalog):
            return None

        if vigencia not in (None, "actual", "todos", "bajas"):
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_INPUT_INVALID, "vigencia debe ser «actual», «bajas» o «todos».")

        return vigencia or "actual"

    def _state_scope(self, catalog: dict, scope: str | None, estado) -> str | None:
        """Predicado de estado de una lectura: el de «conservar bajas» y, en un historico con `vigencia = bajas`, el de las bajas vigentes."""

        state = self._status_predicate(catalog, estado)

        if scope == "bajas":
            return self._combine(state, temporal_sql.current_baja_predicate(f"`{self._table_ref(catalog)}`"))

        return state

    def _read_ref(self, catalog: dict, catalog_id: str, vigencia: str | None = None) -> str:
        """FUENTE DE LECTURA unica del catalogo: la tabla fisica, o la vista `__calc` si tiene campos calculados activos y la funcion esta encendida (entonces la vista debe
        estar al dia). Las ESCRITURAS siempre van a la tabla fisica. Con la bandera apagada no se consulta nada extra: la tabla fisica, como siempre.
        Catalogo historico con `vigencia="actual"`: la vista `<tabla>__actual` (versiones en vigor hoy), que debe estar al dia."""

        if vigencia == "actual" and catalog_vigencia.is_historic(catalog):
            self._read_ref(catalog, catalog_id)                    # fuente completa (y `__calc` al dia si aplica)
            self._assert_actual_fresh(catalog, catalog_id)

            return self._actual_ref(catalog)

        source = self._base_source(catalog, catalog_id, assert_fresh=True)

        # CAT-LOOKUP: con campos REFERENCIA resueltos las lecturas salen de `__ref` (apoyada en `source`). Funcion apagada o sin referencias: sin cambios.
        resolved = reference_read.specs(catalog)

        if not resolved:
            return source

        self._assert_reference_fresh(catalog, catalog_id, resolved)

        return self._reference_ref(catalog)

    def _base_source(self, catalog: dict, catalog_id: str, assert_fresh: bool = False) -> str:
        """Fuente de lectura SIN la vista `__ref`: la tabla fisica, o `__calc` si hay campos calculados activos con la funcion encendida (entonces, con `assert_fresh`, debe estar al dia)."""

        table_ref = self._table_ref(catalog)

        if calculated_fields_enabled():
            fields = self.get_catalog_fields(catalog_id)

            if any(is_calculated(field) for field in fields):
                if assert_fresh:
                    self._assert_view_fresh(catalog, fields, table_ref)

                return self._view_ref(catalog)

        return table_ref

    def _count_source(self, catalog: dict, catalog_id: str, scope: str | None, read_ref: str, condition) -> tuple[str, str | None]:
        """(fuente, predicado) del CONTEO (CL-10, C1). Con referencias resueltas las lecturas salen de `__ref`, pero `__ref` solo AGREGA columnas `_ref_*` a la fuente (LEFT JOIN contra un origen ya agregado por
        llave: no filtra ni multiplica filas del destino), asi que contar sobre `__ref` o sobre su fuente es lo mismo mientras la condicion no use esas columnas. Entonces se cuenta sobre la fuente base
        (la tabla fisica no factura bytes por un COUNT(*)) y, en un Historico con `vigencia = actual`, con el MISMO predicado de vigencia que `__actual`. La busqueda de texto y los filtros por presentacion usan `_ref_*`:
        esos siguen contando sobre la fuente de lectura. `read_ref` ya paso las comprobaciones de frescura y el 409; aqui no se relajan."""

        if not reference_read.specs(catalog):
            return read_ref, None

        if reference_view.COLUMN_PREFIX in (condition.sql if condition else ""):
            return read_ref, None

        predicate = actual_view.IN_FORCE_PREDICATE if (scope == "actual" and catalog_vigencia.is_historic(catalog)) else None

        return self._base_source(catalog, catalog_id), predicate

    # --- Vista `<tabla>__ref` (campos REFERENCIA, CAT-LOOKUP etapa 3). El DDL y la firma los arma reference_view (puro). ---

    def _reference_ref(self, catalog: dict) -> str:
        return reference_view.reference_ref(
            self.validate_identifier(catalog["proyecto_bigquery"]),
            self.validate_identifier(catalog["dataset_bigquery"]),
            self.validate_identifier(catalog["tabla_bigquery"]),
        )

    def _reference_source(self, catalog: dict, fields: list[dict], physical_table):
        """(columnas, fuente) sobre las que se construye `__ref`: las de `__calc` si hay calculados, o las visibles de la tabla."""

        if calculated_fields_enabled() and any(is_calculated(field) and field.get("activo", True) for field in fields):
            return self._view_plan(catalog, fields, physical_table).columns, self._view_ref(catalog)

        physical = [column.name for column in physical_table.schema]
        columns = actual_view.visible_columns([f for f in fields if not is_calculated(f)], physical, temporal_versions.TECHNICAL_COLUMNS)
        # Estado de baja de un Normal con retencion: la lectura de la tabla ya lo devolvia y la vista lo conserva.
        present = {name.upper() for name in physical}
        columns += [name for name in ("_activo", "_fecha_baja") if name.upper() in present]

        return columns, self._table_ref(catalog)

    def _reference_plan(self, catalog: dict, fields: list[dict], physical_table, resolved):
        try:
            columns, source = self._reference_source(catalog, fields, physical_table)

            return reference_view.build_reference_plan(
                self.validate_identifier(catalog["proyecto_bigquery"]),
                self.validate_identifier(catalog["dataset_bigquery"]),
                self.validate_identifier(catalog["tabla_bigquery"]),
                columns,
                source,
                resolved,
                ownership_labels(catalog["catalogo_id"]),
            )
        except calculated_view.CalculatedViewError as error:
            raise CalculatedFieldRejection(409, str(error), error.code) from error

    def _reference_view_involved(self, catalog_id: str) -> bool:
        """El catalogo tiene (o tuvo) campos REFERENCIA y la funcion esta encendida. Se llama tras guardar metadata: un fallo aqui no deshace el cambio."""

        if not reference_read.switch_enabled():
            return False

        try:
            metadata_cache.clear()

            return reference_read.has_reference_fields(catalog_id)
        except Exception:                                     # noqa: BLE001
            logging.getLogger(__name__).error("No se pudo comprobar si el catalogo usa la vista de referencias", exc_info=True)

            return False

    def reference_view_status(self, catalog: dict, fields: list[dict], physical_table) -> dict:
        """Estado de `__ref` frente a la metadata y al origen actuales: requerida / existe / sincronizada / pendiente."""

        existing = self._fetch_table(self._reference_ref(catalog))
        status = {"reference_view_exists": existing is not None}

        try:
            resolved = reference_read.specs(catalog)
        except reference_guard.rk.ReferenceKeyRejection:
            return {**status, "reference_view_required": True, "reference_view_synced": False, "reference_view_pending": True, "reference_view_blocked": True}

        if existing is not None and not reference_view.is_owned_reference_view(existing, catalog["catalogo_id"]):
            return {**status, "reference_view_required": bool(resolved), "reference_view_synced": False, "reference_view_pending": True, "reference_view_blocked": True}

        if not resolved:
            return {**status, "reference_view_required": False, "reference_view_synced": existing is None, "reference_view_pending": existing is not None}

        synced = False

        if existing is not None and physical_table is not None:
            try:
                synced = reference_view.reference_signature(existing) == self._reference_plan(catalog, fields, physical_table, resolved).signature
            except CalculatedFieldRejection:
                synced = False

        return {**status, "reference_view_required": True, "reference_view_synced": synced, "reference_view_pending": not synced}

    @invalidates_metadata
    def sync_reference_view(self, catalog_id: str) -> dict:
        """Crea, reemplaza o elimina `<tabla>__ref` para que coincida con la metadata. Solo con la funcion encendida. Idempotente por firma; un objeto ajeno con ese nombre -> 409."""

        if not reference_read.enabled():
            return {"action": "disabled"}

        metadata_cache.clear()
        catalog = self.get_catalog(catalog_id)
        view_ref = self._reference_ref(catalog)
        existing = self._fetch_table(view_ref)
        owned = existing is not None and reference_view.is_owned_reference_view(existing, catalog["catalogo_id"])
        resolved = reference_read.specs(catalog)

        if existing is not None and not owned:
            if not resolved:
                return {"action": "none", "view": view_ref}

            raise CalculatedFieldRejection(409, "Ya existe un objeto con el nombre de la vista de referencias y no es de este catalogo.", "view_name_taken")

        if not resolved:
            if existing is None:
                return {"action": "none", "view": view_ref}

            bigquery_service.client.delete_table(view_ref, not_found_ok=True)

            return {"action": "dropped", "view": view_ref}

        physical = self._fetch_table(self._table_ref(catalog))

        if physical is None:
            raise CalculatedFieldRejection(409, "Cree la tabla fisica antes de la vista de referencias.", "table_missing")

        if not self._is_managed(physical, catalog):
            raise UnmanagedTableError()

        plan = self._reference_plan(catalog, self.get_catalog_fields(catalog_id), physical, resolved)

        if existing is not None and reference_view.reference_signature(existing) == plan.signature:
            return {"action": "unchanged", "view": view_ref}

        bigquery_service.execute_query(plan.ddl)

        return {"action": "updated" if existing is not None else "created", "view": view_ref, "columns": list(plan.columns)}

    def _assert_reference_fresh(self, catalog: dict, catalog_id: str, resolved) -> None:
        """`__ref` debe existir, ser de este catalogo y coincidir con la metadata; si no, 409 REFERENCE_VIEW_OUTDATED. El resultado positivo se reutiliza hasta 30 s."""

        view_ref = self._reference_ref(catalog)
        key = ("reference_fresh", view_ref, str(catalog["catalogo_id"]).strip().lower())
        hit, _ = metadata_cache.get(key)

        if hit:
            return

        view, physical = reference_read.fan_out(lambda: self._fetch_table(view_ref), lambda: self._fetch_table(self._table_ref(catalog)))
        outdated = reference_guard.rk.ReferenceKeyRejection(reference_guard.rk.REFERENCE_VIEW_OUTDATED)

        if view is None or physical is None or not reference_view.is_owned_reference_view(view, catalog["catalogo_id"]):
            raise outdated

        try:
            expected = self._reference_plan(catalog, self.get_catalog_fields(catalog_id), physical, resolved).signature
        except CalculatedFieldRejection:
            raise outdated from None

        if reference_view.reference_signature(view) != expected:
            raise outdated

        metadata_cache.set(key, True)

    def _drop_reference_view(self, catalog: dict) -> bool:
        """Elimina `__ref` SOLO si es de este catalogo. Con la metadata sin migrar y la funcion apagada no puede existir: no se consulta nada. Va despues de `__actual` y antes de `__calc`."""

        if not reference_guard.guards_active():
            return False

        view_ref = self._reference_ref(catalog)
        view = self._fetch_table(view_ref)

        if view is None or not reference_view.is_owned_reference_view(view, catalog["catalogo_id"]):
            return False

        bigquery_service.client.delete_table(view_ref, not_found_ok=True)

        return True

    # --- Vista `<tabla>__actual` (catalogo historico, H8/H14). El DDL y la firma los arma actual_view (puro). ---

    def _actual_ref(self, catalog: dict) -> str:
        return actual_view.actual_ref(
            self.validate_identifier(catalog["proyecto_bigquery"]),
            self.validate_identifier(catalog["dataset_bigquery"]),
            self.validate_identifier(catalog["tabla_bigquery"]),
        )

    def _actual_plan(self, catalog: dict, fields: list[dict], physical_table):
        """Plan de `__actual`: sobre `__calc` si hay campos calculados activos (y la funcion esta encendida), si no sobre la tabla. Un problema es un 409 funcional."""

        project = self.validate_identifier(catalog["proyecto_bigquery"])
        dataset = self.validate_identifier(catalog["dataset_bigquery"])
        table = self.validate_identifier(catalog["tabla_bigquery"])
        physical = [column.name for column in physical_table.schema]
        labels = ownership_labels(catalog["catalogo_id"])
        calculated = calculated_fields_enabled() and any(is_calculated(field) and field.get("activo", True) for field in fields)

        try:
            resolved = reference_read.specs(catalog)

            if resolved:
                plan = self._reference_plan(catalog, fields, physical_table, resolved)

                return actual_view.build_actual_plan(project, dataset, table, plan.columns, calculated, labels, source=plan.view_ref)

            if calculated:
                columns = self._view_plan(catalog, fields, physical_table).columns
            else:
                columns = actual_view.visible_columns([f for f in fields if not is_calculated(f)], physical, temporal_versions.TECHNICAL_COLUMNS)

            return actual_view.build_actual_plan(project, dataset, table, columns, calculated, labels)
        except calculated_view.CalculatedViewError as error:
            raise CalculatedFieldRejection(409, str(error), error.code) from error

    def actual_view_status(self, catalog: dict, fields: list[dict], physical_table, fetch_view=None) -> dict:
        """Estado de `__actual` frente a la metadata actual: existe / sincronizada / pendiente (consulta BigQuery, sin cache). `fetch_view` (PERF-3, opcional): la vista ya pedida."""

        existing = fetch_view() if fetch_view is not None else self._fetch_table(self._actual_ref(catalog))
        owned = existing is not None and actual_view.is_owned_actual_view(existing, catalog["catalogo_id"])

        if existing is not None and not owned:
            return {"actual_view_exists": True, "actual_view_synced": False, "actual_view_pending": True, "actual_view_blocked": True}

        synced = False

        if existing is not None and physical_table is not None:
            try:
                synced = actual_view.actual_signature(existing) == self._actual_plan(catalog, fields, physical_table).signature
            except (CalculatedFieldRejection, reference_guard.rk.ReferenceKeyRejection):
                synced = False

        return {"actual_view_exists": existing is not None, "actual_view_synced": synced, "actual_view_pending": not synced}

    @invalidates_metadata
    def sync_actual_view(self, catalog_id: str) -> dict:
        """Crea o reemplaza `<tabla>__actual` para que coincida con la metadata. Solo catalogos historicos; requiere la tabla fisica administrada. Idempotente por firma. Un objeto ajeno con ese nombre -> 409."""

        metadata_cache.clear()
        catalog = self.get_catalog(catalog_id)

        if not catalog_vigencia.is_historic(catalog):
            return {"action": "none"}

        fields = self.get_catalog_fields(catalog_id)
        view_ref = self._actual_ref(catalog)
        existing = self._fetch_table(view_ref)

        if existing is not None and not actual_view.is_owned_actual_view(existing, catalog["catalogo_id"]):
            raise CalculatedFieldRejection(409, "Ya existe un objeto con el nombre de la vista del estado vigente y no es de este catalogo.", "view_name_taken")

        physical = self._fetch_table(self._table_ref(catalog))

        if physical is None:
            raise CalculatedFieldRejection(409, "Cree la tabla fisica antes de la vista del estado vigente.", "table_missing")

        if not self._is_managed(physical, catalog):
            raise UnmanagedTableError()

        plan = self._actual_plan(catalog, fields, physical)

        if existing is not None and actual_view.actual_signature(existing) == plan.signature:
            return {"action": "unchanged", "view": view_ref}

        bigquery_service.execute_query(plan.ddl)

        return {"action": "updated" if existing is not None else "created", "view": view_ref, "columns": list(plan.columns)}

    def _assert_actual_fresh(self, catalog: dict, catalog_id: str) -> None:
        """`__actual` debe existir, ser de este catalogo y coincidir con la metadata; si no, 409 TEMPORAL_VIEW_STALE. El resultado positivo se reutiliza hasta 30 s."""

        view_ref = self._actual_ref(catalog)
        key = ("actual_fresh", view_ref, str(catalog["catalogo_id"]).strip().lower())
        hit, _ = metadata_cache.get(key)

        if hit:
            return

        view = self._fetch_table(view_ref)
        physical = self._fetch_table(self._table_ref(catalog))

        if view is None or physical is None or not actual_view.is_owned_actual_view(view, catalog["catalogo_id"]):
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_VIEW_STALE)

        try:
            expected = self._actual_plan(catalog, self.get_catalog_fields(catalog_id), physical).signature
        except CalculatedFieldRejection:
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_VIEW_STALE)

        if actual_view.actual_signature(view) != expected:
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_VIEW_STALE)

        metadata_cache.set(key, True)

    def _drop_calculated_view(self, catalog: dict) -> bool:
        """Elimina la vista `__calc` del catalogo SOLO si es suya (etiquetas); un objeto ajeno con ese nombre no se toca. Solo con la bandera encendida."""

        if not calculated_fields_enabled():
            return False

        view_ref = self._view_ref(catalog)
        view = self._fetch_table(view_ref)

        if view is None or not calculated_view.is_owned_view(view, catalog["catalogo_id"]):
            return False

        bigquery_service.client.delete_table(view_ref, not_found_ok=True)

        return True

    def _drop_actual_view(self, catalog: dict) -> bool:
        """Elimina la vista `__actual` de un catalogo con historial por vigencia SOLO si es suya (etiquetas de propiedad y tipo); un objeto ajeno con ese nombre no se toca. Un catalogo `actual` no la tiene:
        no se consulta nada. Idempotente: si ya no existe no falla. Se llama ANTES de `__calc` y de la tabla de las que depende (una vista que apunta a un objeto borrado queda rota)."""

        if not catalog_vigencia.is_historic(catalog):
            return False

        view_ref = self._actual_ref(catalog)
        view = self._fetch_table(view_ref)

        if view is None or not actual_view.is_owned_actual_view(view, catalog["catalogo_id"]):
            return False

        bigquery_service.client.delete_table(view_ref, not_found_ok=True)

        return True

    def _assert_dependents_accept_type(self, fields: list[dict], current: dict, new_type: str) -> None:
        """409 si cambiar el tipo de `current` deja invalida alguna formula que lo usa o cambia el tipo de salida de un campo calculado (no se invalida nada en silencio)."""

        dependents = self._calculated_dependents(fields, current["campo_id"])

        if not dependents:
            return

        candidate = [dict(field, tipo=new_type) if field["campo_id"] == current["campo_id"] else field for field in fields]
        broken = []

        for dependent in dependents:
            try:
                output = calculated_fields.validate_formula(dependent["calculo"], candidate).output_type
            except calculated_fields.CalculatedFieldValidationError:
                broken.append(dependent["nombre_campo"])
                continue

            if output != str(dependent["tipo"]).upper():
                broken.append(dependent["nombre_campo"])

        if broken:
            raise CalculatedFieldRejection(
                409,
                f'No se puede cambiar el tipo del campo "{current["nombre_campo"]}": lo usan los campos calculados {", ".join(broken)}.',
                "dependency_type_change",
            )

    @invalidates_metadata
    def set_field_description(self, catalog_id: str, campo_id: str, description) -> dict:
        """Descripcion funcional de un campo (texto para quien captura o consulta; nunca informacion tecnica). Vacia = sin descripcion. No toca la tabla fisica."""

        text = " ".join(str(description or "").split())

        if len(text) > MAX_FIELD_DESCRIPTION:
            raise HTTPException(status_code=400, detail=f"La descripción admite como máximo {MAX_FIELD_DESCRIPTION} caracteres.")

        if any(unicodedata.category(char).startswith("C") for char in text):
            raise HTTPException(status_code=400, detail="La descripción contiene caracteres no permitidos.")

        if not any(field["campo_id"] == campo_id for field in self.get_catalog_fields(catalog_id)):
            raise HTTPException(status_code=404, detail="Campo no encontrado")

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"

        try:
            bigquery_service.client.query(
                f"UPDATE `{base}.catalogos_campos` SET descripcion = @descripcion, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE catalogo_id = @catalogo_id AND campo_id = @campo_id AND activo = TRUE",
                job_config=bigquery.QueryJobConfig(query_parameters=[
                    bigquery.ScalarQueryParameter("descripcion", "STRING", text or None),
                    bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id),
                    bigquery.ScalarQueryParameter("campo_id", "STRING", campo_id),
                ]),
            ).result()
        except BadRequest as error:
            if "descripcion" in str(error).lower():
                raise HTTPException(status_code=409, detail="Las descripciones de los campos todavía no están disponibles.") from None

            raise

        return {"status": "ok", "message": "Descripción guardada correctamente", "descripcion": text or None}

    @invalidates_metadata
    def update_catalog_field(
        self,
        catalog_id: str,
        campo_id: str,
        etiqueta: str,
        tipo: str | None,
        obligatorio: bool,
        orden: int,
        # UNSET = la peticion no trae `calculo` (nada cambia). null/dict solo se aceptan en un campo ya calculado; convertir normal <-> calculado se rechaza.
        calculo=UNSET,
    ):
        catalog = self.get_catalog(catalog_id)

        # Catalogo de OBJETIVOS: la version de la fila de control se lee ANTES de los campos y estos se leen sin cache; si el PUT cambia el tipo de un campo normal, la escritura exige que esa
        # version siga igual (`_guarded_control_step`), de modo que la decision de `objective_integrity` se toma sobre un estado que nadie cambio entretanto. Catalogo normal: sin cambios.
        objective = objective_rules.applies(catalog)
        expected_version = self._control_version(catalog_id) if objective else None
        existing_fields = self._fields_fresh(catalog_id) if objective else self.get_catalog_fields(catalog_id)
        current = next((item for item in existing_fields if item["campo_id"] == campo_id), None)
        current_calculated = current is not None and is_calculated(current)

        if calculo is not UNSET and calculo is not None and not calculated_fields_enabled():
            raise CalculatedFieldRejection(400, MSG_CALCULATED_DISABLED, "calculated_disabled")

        if current is not None and calculo is not UNSET:
            # V1 bloquea la conversion en ambos sentidos. Un campo normal con `calculo: null` no cambia nada.
            if (calculo is None) == current_calculated:
                raise CalculatedFieldRejection(409, MSG_CALCULATED_CONVERSION, "calculated_conversion")

        if current_calculated:
            return self._update_calculated_field(catalog_id, campo_id, etiqueta, tipo, orden, calculo, existing_fields, current)

        field_type = str(tipo).upper()

        if field_type not in ALLOWED_FIELD_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Tipo no soportado: {field_type}",
            )

        others = [item for item in existing_fields if item["campo_id"] != campo_id]
        self._assert_image_not_required(current, field_type, obligatorio, image_operations.available(catalog, [*others, {"tipo": field_type}]))
        self._assert_single_required_image(others, field_type == "IMAGEN" and current is not None and str(current.get("tipo", "")).upper() != "IMAGEN")

        if current is not None and str(current.get("tipo", "")).upper() != field_type:
            # CAT-LOOKUP: el campo llave de referencia (declarado o reservado) no cambia de tipo. Solo con la funcion encendida.
            from app.services.reference_key_service import reference_key_service

            reference_key_service.assert_field_change_allowed(catalog_id, campo_id)

        for existing in existing_fields:
            if (
                existing["campo_id"] != campo_id
                and existing["orden"] == orden
            ):
                raise HTTPException(
                    status_code=409,
                    detail=f"Ya existe un campo con el orden {orden} en este catalogo",
                )

        # Una vez que el campo tiene columna fisica su tipo no se puede cambiar (la aplicacion solo agrega columnas, no altera tipos): evita metadata != BigQuery.
        # Unica excepcion: un campo que YA quedo con otro tipo que su columna (datos anteriores) puede volver a un tipo compatible con ella.
        if current is not None and field_type != str(current["tipo"]).upper():
            self._assert_not_temporal_configuration(catalog, current)

            # Dejar de ser IMAGEN el ultimo campo de imagen de un catalogo con imagenes rompe el mismo invariante que eliminarlo.
            image_problem = image_integrity.check_field_removal(catalog, existing_fields, campo_id, new_type=field_type)

            if image_problem is not None:
                raise CatalogIntegrityRejection(409, image_problem.message, image_problem.code)

            # Objetivos: el cambio de tipo no puede hacer desaparecer el ultimo STRING / DATE / NUMERIC normal y activo (misma regla que eliminarlo; D3: un requisito que ya faltaba no bloquea).
            if objective:
                objective_problem = objective_rules.type_change_problem(existing_fields, campo_id, field_type)

                if objective_problem is not None:
                    raise ObjectiveRejection(objective_problem)

            # Si una formula usa este campo, el nuevo tipo no puede dejarla invalida ni cambiar su tipo de salida (409; nada se invalida en silencio).
            self._assert_dependents_accept_type(existing_fields, current, field_type)
            self._assert_type_change_allowed(catalog, current, field_type)

        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos_campos`
        SET
            etiqueta = @etiqueta,
            tipo = @tipo,
            obligatorio = @obligatorio,
            orden = @orden,
            fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE campo_id = @campo_id
          AND catalogo_id = @catalogo_id
        """

        query_parameters = [
            bigquery.ScalarQueryParameter("etiqueta", "STRING", etiqueta),
            bigquery.ScalarQueryParameter("tipo", "STRING", field_type),
            bigquery.ScalarQueryParameter("obligatorio", "BOOL", obligatorio),
            bigquery.ScalarQueryParameter("orden", "INT64", orden),
            bigquery.ScalarQueryParameter("campo_id", "STRING", campo_id),
            bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id),
        ]

        # Solo un cambio REAL de `orden` toma el control (y paga ~5 s de transaccion); etiqueta/obligatorio/tipo con el mismo orden siguen siendo una sentencia simple. EXCEPCION: en un catalogo
        # de objetivos un cambio de TIPO tambien toma el control (con la comprobacion de version): una sola transaccion aunque cambien orden y tipo a la vez.
        type_changed = current is not None and field_type != str(current["tipo"]).upper()

        # CAT-LOOKUP etapa 2: el cambio de tipo en un catalogo ORIGEN va en transaccion con su control (la llave y los campos que usan las referencias no cambian de tipo).
        reference_steps = reference_guard.field_change_guard(catalog, campo_id, type_change=True) if type_changed else None

        self._execute_field_update(
            catalog_id, campo_id, query, query_parameters, orden, current is not None and current["orden"] != orden,
            expected_version=expected_version if (objective and type_changed) else None, reference_steps=reference_steps,
        )

        result = {
            "status": "ok",
            "message": "Campo actualizado correctamente",
            "campo_id": campo_id,
        }

        self._sync_view_after_normal_field_change(catalog_id, existing_fields, result)

        return result

    def _execute_field_update(self, catalog_id: str, campo_id: str, query: str, query_parameters: list, orden: int, order_changed: bool, expected_version: int | None = None,
                              reference_steps: tuple[str, list] | None = None) -> None:
        """Ejecuta el UPDATE de UN campo (PUT). Sin cambio de `orden` el flujo es el de siempre (una sentencia, sin transaccion: nombre y orden no cambian, la invariancia no esta en juego).
        Con cambio de `orden` TODO el UPDATE (etiqueta, tipo, obligatorio, orden, formula) va en una transaccion con la MISMA fila de control que las altas y el reorden: CONTROL -> comprobar
        que el orden no es de otro campo activo (ya con el control) -> UPDATE -> exigir 1 fila -> COMMIT. Se confirma todo junto o se revierte todo junto."""

        # `expected_version` (solo objetivos con cambio de tipo): la misma transaccion con la fila de control, con el control COMPARADO contra la version leida antes de evaluar la integridad.
        if reference_steps is not None and not order_changed and expected_version is None:
            # CAT-LOOKUP etapa 2: control de referencias del catalogo -> comprobaciones -> UPDATE -> 1 fila, en una transaccion.
            self._run_structure_transaction(
                f"BEGIN TRANSACTION;\n{reference_steps[0]}\n{query.strip()};\nIF @@row_count != 1 THEN RAISE USING MESSAGE = '{FIELD_PUT_MISSING_MARK}'; END IF;\nCOMMIT TRANSACTION;",
                list(query_parameters) + list(reference_steps[1]), catalog_id,
                marks={FIELD_PUT_MISSING_MARK: lambda: HTTPException(status_code=404, detail="Campo no encontrado")},
            )

            return

        if not order_changed and expected_version is None:
            job = bigquery_service.client.query(query, job_config=bigquery.QueryJobConfig(query_parameters=query_parameters))
            job.result()

            if job.num_dml_affected_rows == 0:
                raise HTTPException(status_code=404, detail="Campo no encontrado")

            return

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        control = self._control_step(base) if expected_version is None else self._guarded_control_step(base)

        if expected_version is not None:
            query_parameters = query_parameters + [bigquery.ScalarQueryParameter("expected_version", "INT64", expected_version)]

        if reference_steps is not None:
            query_parameters = list(query_parameters) + list(reference_steps[1])

        script = f"""
          BEGIN TRANSACTION;

          -- 0) CAT-LOOKUP etapa 2 (solo catalogo origen con cambio de tipo): control de referencias y comprobaciones.
          {reference_steps[0] if reference_steps is not None else ''}

          -- 1) CONTROL: UPDATE de la fila del catalogo (exige exactamente una fila).
          {control.strip()}

          -- 2) COMPROBACION, ya con el control: el nuevo orden no pertenece a OTRO campo activo del catalogo.
          IF (
            SELECT COUNT(*) FROM `{base}.catalogos_campos` c
            WHERE c.catalogo_id = @catalogo_id AND c.activo = TRUE AND c.orden = @orden AND c.campo_id != @campo_id
          ) > 0 THEN
            RAISE USING MESSAGE = '{FIELD_ORDER_TAKEN_MARK}';
          END IF;

          -- 3) ACTUALIZACION del campo (todos sus atributos juntos).
          {query.strip()};

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{FIELD_PUT_MISSING_MARK}';
          END IF;

          COMMIT TRANSACTION;
        """

        self._run_structure_transaction(
            script,
            query_parameters,
            catalog_id,
            marks={
                FIELD_ORDER_TAKEN_MARK: lambda: HTTPException(status_code=409, detail=f"Ya existe un campo con el orden {orden} en este catalogo"),
                FIELD_PUT_MISSING_MARK: lambda: HTTPException(status_code=404, detail="Campo no encontrado"),
            },
        )

    def _sync_view_after_normal_field_change(self, catalog_id: str, fields: list[dict], result: dict) -> None:
        """Cambiar el orden o desactivar un campo NORMAL de un catalogo con calculados modifica el SELECT de la vista `__calc`. `_auto_sync_view` decide por la firma si hay algo que
        regenerar (sin cambios: no ejecuta DDL) y un fallo no deshace la metadata: la vista queda pendiente y las lecturas responden 409. Sin calculados o con la bandera apagada no hace nada
        y la respuesta es la de siempre."""

        calculated = calculated_fields_enabled() and any(is_calculated(field) for field in fields)

        # Un campo normal que cambia tambien altera el SELECT de `__ref` (y el de `__actual` apoyada en ella).
        if calculated or self._reference_view_involved(catalog_id):
            result["vista"] = self._auto_sync_view(catalog_id)

    def _update_calculated_field(self, catalog_id, campo_id, etiqueta, tipo, orden, calculo, existing_fields, current) -> dict:
        """Actualiza un campo CALCULADO: etiqueta, orden y (opcional) la formula. El tipo se deriva de la formula y no es obligatorio."""

        for existing in existing_fields:
            if existing["campo_id"] != campo_id and existing["orden"] == orden:
                raise HTTPException(status_code=409, detail=f"Ya existe un campo con el orden {orden} en este catalogo")

        if calculo is UNSET:
            formula = current["calculo"]
            compiled = self._compile_calculation(formula, existing_fields)        # la formula guardada debe seguir siendo valida
            formula_json = None
        else:
            if isinstance(calculo, dict) and calculo.get("op") == calculated_fields.OP_LOOKUP:
                calculo = {**calculo, "tipo": self._lookup_source(catalog, calculo)[0]}

            compiled = self._compile_calculation(calculo, existing_fields)
            formula_json = json.dumps(compiled.to_dict(), ensure_ascii=False, separators=(",", ":"))

        self._assert_declared_type_matches(tipo, compiled.output_type)

        set_calculo = ",\n            calculo = PARSE_JSON(@calculo)" if formula_json is not None else ""

        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos_campos`
        SET
            etiqueta = @etiqueta,
            tipo = @tipo,
            obligatorio = FALSE,
            orden = @orden,
            fecha_actualizacion = CURRENT_TIMESTAMP(){set_calculo}
        WHERE campo_id = @campo_id
          AND catalogo_id = @catalogo_id
        """

        query_parameters = [
            bigquery.ScalarQueryParameter("etiqueta", "STRING", etiqueta),
            bigquery.ScalarQueryParameter("tipo", "STRING", compiled.output_type),
            bigquery.ScalarQueryParameter("orden", "INT64", orden),
            bigquery.ScalarQueryParameter("campo_id", "STRING", campo_id),
            bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id),
        ]

        if formula_json is not None:
            query_parameters.append(bigquery.ScalarQueryParameter("calculo", "STRING", formula_json))

        self._execute_field_update(catalog_id, campo_id, query, query_parameters, orden, current["orden"] != orden)

        # La vista `__calc` (DDL) queda FUERA de la transaccion, como en el resto de operaciones: si falla, la metadata se conserva y la vista queda pendiente.
        result = {"status": "ok", "message": "Campo actualizado correctamente", "campo_id": campo_id}
        result.update(self._calculated_summary(compiled, existing_fields))
        result["vista"] = self._auto_sync_view(catalog_id)

        return result

    def _assert_type_change_allowed(self, catalog: dict, current: dict, new_type: str) -> None:
        """409 si el campo ya tiene columna fisica y el cambio de tipo no es una reparacion hacia el tipo de esa columna. Consulta BigQuery (sin cache)."""

        bq_table = self._fetch_table(self._table_ref(catalog))

        if bq_table is None:
            return                                    # sin tabla fisica el tipo sigue siendo editable

        if not self._is_managed(bq_table, catalog):
            raise UnmanagedTableError()

        actual = self._physical_types(bq_table).get(str(current["nombre_campo"]).upper())

        if actual is None:
            return                                    # el campo aun no tiene columna fisica

        stored_matches_column = sql_type(current["tipo"]) == actual

        if stored_matches_column or sql_type(new_type) != actual:
            raise HTTPException(status_code=409, detail=MSG_TYPE_LOCKED)

    def _assert_no_type_clash(self, catalog: dict, field_name: str, field_type: str) -> None:
        """Un campo NUEVO (p. ej. recreado tras desactivar otro con el mismo nombre) no puede tener otro tipo que una columna fisica ya existente con ese nombre."""

        bq_table = self._fetch_table(self._table_ref(catalog))

        if bq_table is None or not self._is_managed(bq_table, catalog):
            return

        actual = self._physical_types(bq_table).get(field_name.upper())

        if actual is not None and actual != sql_type(field_type):
            raise HTTPException(status_code=409, detail=MSG_TYPE_CLASH)

    def _deactivate_field_guarded(self, catalog_id: str, campo_id: str, update_sql: str, query_parameters: list, expected_version: int, reference_steps: tuple[str, list] | None = None) -> None:
        """Baja de UN campo de un catalogo de objetivos dentro de la transaccion con la fila de control: CONTROL (comparando la version leida antes de evaluar la integridad) -> UPDATE ->
        exigir 1 fila -> COMMIT. Un conflicto es FIELD_STRUCTURE_CONFLICT (409, nada escrito); un campo inexistente, 404."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        script = f"""
          BEGIN TRANSACTION;

          -- 0) CAT-LOOKUP etapa 2 (solo catalogo origen): control de referencias y comprobaciones.
          {reference_steps[0] if reference_steps is not None else ''}

          -- 1) CONTROL: UPDATE de la fila del catalogo comparando la version leida antes de decidir.
          {self._guarded_control_step(base).strip()}

          -- 2) BAJA del campo.
          {update_sql.strip()};

          IF @@row_count != 1 THEN
            RAISE USING MESSAGE = '{FIELD_PUT_MISSING_MARK}';
          END IF;

          COMMIT TRANSACTION;
        """

        self._run_structure_transaction(
            script,
            list(query_parameters) + [bigquery.ScalarQueryParameter("expected_version", "INT64", expected_version)] + list(reference_steps[1] if reference_steps is not None else []),
            catalog_id,
            marks={FIELD_PUT_MISSING_MARK: lambda: HTTPException(status_code=404, detail="Campo no encontrado")},
        )

    def _assert_not_temporal_configuration(self, catalog: dict, field: dict | None) -> None:
        """Catalogo historico CON tabla fisica: un campo de clave de negocio o versionado no se elimina, desactiva ni cambia de tipo (H13; la configuracion es inmutable)."""

        start = field is not None and field.get("nombre_campo") == catalog.get("campo_fecha_inicio")          # historico automatico

        if not catalog_vigencia.is_historic(catalog) or not (start or catalog_vigencia.field_is_configuration(field)):
            return

        if self._fetch_table(self._table_ref(catalog)) is not None:
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_CONFIGURATION_IMMUTABLE)

    # --- CAT-LOOKUP, etapa 1: llave de referencia (logica en app/services/reference_key_service.py; apagada por defecto) ---

    @invalidates_metadata
    def set_reference_key(self, catalog_id: str, body, actor: dict) -> dict:
        """Declara o retira la llave de referencia del catalogo (PUT /catalogs/{id}/reference-key)."""

        from app.services.reference_key_service import reference_key_service

        return reference_key_service.set_reference_key(catalog_id, body, actor)

    def repair_reference_controls(self, catalog_id: str, actor: dict) -> dict:
        """Reparacion auditada de las tablas de control de referencias del catalogo y de su organizacion."""

        from app.services.reference_key_service import reference_key_service

        return reference_key_service.repair_controls(catalog_id, actor)

    # --- CAT-LOOKUP etapa 3: lectura de referencias (reference_read; solo SELECT) ----

    def reference_options(self, catalog: dict, campo_id: str, q: str | None = None, limit: int | None = None, cursor: str | None = None) -> dict:
        return reference_read.options(catalog, campo_id, q=q, limit=limit, cursor=cursor)

    def incoming_references(self, catalog: dict) -> dict:
        return reference_read.incoming_references(catalog)

    def enable_retention(self, catalog_id: str, actor: dict) -> dict:
        """Activa «conservar bajas» en un catalogo que ya existe (irreversible)."""

        from app.services.reference_key_service import reference_key_service

        return reference_key_service.enable_retention(catalog_id, actor)

    def disable_reference_protection(self, catalog_id: str, actor: dict) -> dict:
        """Salida auditada del modo protegido (solo SUPER_ADMIN)."""

        from app.services.reference_key_service import reference_key_service

        return reference_key_service.disable_protection(catalog_id, actor)

    @invalidates_metadata
    def set_vigencia_config(self, catalog_id: str, clave_negocio, versionado) -> dict:
        """Fija la configuracion de un catalogo HISTORICO: campos de clave de negocio y campos versionados (por nombre; se guardan como banderas del campo). Solo mientras NO exista la
        tabla fisica (H13: despues es inmutable). La configuracion resultante debe ser valida (al menos una clave; ni calculados ni imagen; un campo no es clave y versionado a la vez)."""

        catalog = self.get_catalog(catalog_id)

        if not catalog_vigencia.is_historic(catalog):
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_NOT_HISTORIC)

        if self._fetch_table(self._table_ref(catalog)) is not None:
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_CONFIGURATION_IMMUTABLE)

        for names in (clave_negocio, versionado):
            if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
                raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_INPUT_INVALID, "clave_negocio y versionado deben ser listas de nombres de campo.")

        fields = self._fields_fresh(catalog_id)
        by_name = {field["nombre_campo"].upper(): field for field in fields}
        keys = {name.upper() for name in clave_negocio}
        versioned = {name.upper() for name in versionado}
        unknown = sorted((keys | versioned) - set(by_name))

        if unknown:
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_CONFIGURATION_INVALID, f"Campos desconocidos: {', '.join(unknown)}.", reason="unknown_field")

        candidate = [dict(field, clave_negocio=field["nombre_campo"].upper() in keys, versionado=field["nombre_campo"].upper() in versioned) for field in fields]
        catalog_vigencia.validate_configuration(candidate)
        start = str(catalog.get("campo_fecha_inicio") or "").upper()

        # Historico automatico: al menos un campo genera versiones y la fecha inicial no es clave ni lo genera.
        if start and (not versioned or start in keys or start in versioned):
            raise catalog_vigencia.TemporalRejection(
                catalog_vigencia.TEMPORAL_CONFIGURATION_INVALID,
                "El histórico automático necesita al menos un campo que genere versiones, distinto de la fecha inicial; la fecha inicial tampoco puede ser clave.", reason="history_auto",
            )

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        key_ids = [field["campo_id"] for field in candidate if field["clave_negocio"]]
        versioned_ids = [field["campo_id"] for field in candidate if field["versionado"]]

        statement = f"""
            UPDATE `{base}.catalogos_campos`
            SET clave_negocio = campo_id IN UNNEST(@key_ids), versionado = campo_id IN UNNEST(@versioned_ids), fecha_actualizacion = CURRENT_TIMESTAMP()
            WHERE catalogo_id = @catalogo_id AND activo = TRUE
            """
        parameters = [
            bigquery.ArrayQueryParameter("key_ids", "STRING", key_ids),
            bigquery.ArrayQueryParameter("versioned_ids", "STRING", versioned_ids),
            bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id),
        ]
        # CAT-LOOKUP (ADR-LK-002): en un catalogo protegido o con llave la configuracion cambia bajo su control.
        guard = reference_guard.vigencia_guard(catalog)

        if guard is not None:
            self._run_structure_transaction(
                f"BEGIN TRANSACTION;\n{guard[0]}\n{statement.strip()};\nCOMMIT TRANSACTION;", parameters + guard[1], catalog_id,
            )
        else:
            bigquery_service.client.query(statement, job_config=bigquery.QueryJobConfig(query_parameters=parameters)).result()

        return {
            "status": "ok", "message": "Configuración de vigencia guardada",
            "clave_negocio": catalog_vigencia.key_field_names(candidate), "versionado": catalog_vigencia.versioned_field_names(candidate),
        }

    @invalidates_metadata
    def deactivate_catalog_field(
        self,
        catalog_id: str,
        campo_id: str,
    ):
        catalog = self.get_catalog(catalog_id)

        summary = {}

        # Catalogo de OBJETIVOS: version de control ANTES de los campos (que se leen sin cache). Catalogo normal: lectura de siempre, sin transaccion y sin cambios.
        objective = objective_rules.applies(catalog)
        expected_version = self._control_version(catalog_id) if objective else None

        # Siempre se leen los campos: con la funcion apagada y campos calculados existentes esta lectura responde 409 (no se elimina una dependencia a ciegas).
        fields = self._fields_fresh(catalog_id) if objective else self.get_catalog_fields(catalog_id)

        self._assert_not_temporal_configuration(catalog, next((field for field in fields if field["campo_id"] == campo_id), None))

        # CAT-LOOKUP: el campo llave de referencia (declarado o reservado) no se desactiva. Solo con la funcion encendida.
        from app.services.reference_key_service import reference_key_service

        reference_key_service.assert_field_change_allowed(catalog_id, campo_id)

        # Objetivos: no se elimina ni desactiva el ultimo STRING / DATE / NUMERIC normal y activo (un requisito que ya faltaba no bloquea; los calculados y los demas tipos no cuentan).
        guarded = False

        if objective:
            objective_problem = objective_rules.removal_problem(fields, campo_id)

            if objective_problem is not None:
                raise ObjectiveRejection(objective_problem)

            target_field = next((field for field in fields if field["campo_id"] == campo_id), None)
            # Un calculado no cuenta ni puede volverse normal: su baja no puede afectar los requisitos y no necesita el control. Todo campo NORMAL de un objetivo se da de baja bajo el control.
            guarded = target_field is not None and not is_calculated(target_field)

        # Un catalogo con imagenes no se queda sin campo IMAGEN activo ni sin su campo de nombre de imagen (409; sin imagenes no cambia nada).
        image_problem = image_integrity.check_field_removal(catalog, fields, campo_id)

        if image_problem is not None:
            raise CatalogIntegrityRejection(409, image_problem.message, image_problem.code)

        if calculated_fields_enabled():
            target = next((field for field in fields if field["campo_id"] == campo_id), None)
            dependents = self._calculated_dependents(fields, campo_id)

            # Sin cascada: si un campo calculado lo usa, 409 con los campos afectados; primero se elimina el calculado.
            if dependents:
                label = target["nombre_campo"] if target is not None else campo_id
                raise CalculatedFieldRejection(
                    409,
                    f'No se puede eliminar el campo "{label}": lo usan los campos calculados '
                    f'{", ".join(dependent["nombre_campo"] for dependent in dependents)}. Elimine primero esos campos calculados.',
                    "field_has_dependents",
                )

            if target is not None and is_calculated(target):
                try:
                    summary = self._calculated_summary(self._compile_calculation(target["calculo"], fields), fields)
                except CalculatedFieldRejection:
                    summary = {"calculado": True}            # formula danada: se puede eliminar igual; solo falta el detalle

        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos_campos`
        SET
            activo = FALSE,
            fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE campo_id = @campo_id
          AND catalogo_id = @catalogo_id
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "campo_id",
                    "STRING",
                    campo_id,
                ),
                bigquery.ScalarQueryParameter(
                    "catalogo_id",
                    "STRING",
                    catalog_id,
                ),
            ]
        )

        # CAT-LOOKUP etapa 2: en un catalogo ORIGEN la baja del campo se decide con su control tomado (no es la llave ni lo usa ninguna referencia).
        reference_steps = reference_guard.field_change_guard(catalog, campo_id, type_change=False)

        if guarded:
            self._deactivate_field_guarded(catalog_id, campo_id, query, job_config.query_parameters, expected_version, reference_steps=reference_steps)
        elif reference_steps is not None:
            self._run_structure_transaction(
                f"BEGIN TRANSACTION;\n{reference_steps[0]}\n{query.strip()};\nIF @@row_count != 1 THEN RAISE USING MESSAGE = '{FIELD_PUT_MISSING_MARK}'; END IF;\nCOMMIT TRANSACTION;",
                list(job_config.query_parameters) + list(reference_steps[1]), catalog_id,
                marks={FIELD_PUT_MISSING_MARK: lambda: HTTPException(status_code=404, detail="Campo no encontrado")},
            )
        else:
            job = bigquery_service.client.query(
                query,
                job_config=job_config,
            )

            job.result()

            if job.num_dml_affected_rows == 0:
                raise HTTPException(
                    status_code=404,
                    detail="Campo no encontrado",
                )

        result = {
            "status": "ok",
            "message": "Campo eliminado correctamente",
            "campo_id": campo_id,
        }

        result.update(summary)

        if summary:
            # Eliminado un campo calculado: se regenera la vista (o se elimina si era el ultimo).
            result["vista"] = self._auto_sync_view(catalog_id)
        else:
            # Campo normal que ninguna formula usa (las dependencias ya se rechazaron arriba): la vista deja de exponer su columna; la columna fisica no se toca.
            self._sync_view_after_normal_field_change(catalog_id, fields, result)

        return result

    @invalidates_users
    @invalidates_metadata
    def deactivate_catalog(self, catalog_id: str):
        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`
        SET
            activo = FALSE,
            fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE catalogo_id = @catalogo_id
          AND activo = TRUE
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "catalogo_id",
                    "STRING",
                    catalog_id,
                ),
            ]
        )

        # CAT-LOOKUP etapa 2 (CL-06): un catalogo origen o destino de referencias se desactiva bajo los controles (organizacion -> catalogo); con referencias entrantes activas, 409.
        if reference_guard.guards_active():
            catalog = self.get_catalog(catalog_id)
            guard = reference_guard.catalog_state_guard(catalog, query, organization_id=catalog.get("organizacion_id"))

            if guard is not None:
                try:
                    reference_guard.run_catalog_state(guard, job_config.query_parameters, catalog.get("organizacion_id"))
                except reference_guard.rk.ReferenceKeyRejection as rejection:
                    if rejection.code == reference_guard.rk.REFERENCE_TARGET_INVALID:
                        raise HTTPException(status_code=404, detail="Catalogo no encontrado o ya esta inactivo") from rejection

                    raise

                return {"status": "ok", "message": "Catalogo desactivado correctamente", "catalogo_id": catalog_id}

        job = bigquery_service.client.query(
            query,
            job_config=job_config,
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            raise HTTPException(
                status_code=404,
                detail="Catalogo no encontrado o ya esta inactivo",
            )

        return {
            "status": "ok",
            "message": "Catalogo desactivado correctamente",
            "catalogo_id": catalog_id,
        }

    @invalidates_users
    @invalidates_metadata
    def reactivate_catalog(self, catalog_id: str):
        """Reactiva un catalogo inactivo. Una solicitud de borrado pendiente deja de tener sentido (solicitar y aprobar exigen un catalogo inactivo), asi que la MISMA sentencia
        la limpia con la convencion de `reject_permanent_deletion`: si no, al volver a desactivarlo reaparecia como una solicitud antigua que un SUPER_ADMIN podia aprobar. Una
        eliminacion en curso (`borrado_estado`) sigue bloqueando la reactivacion (409) y no se toca nada."""

        self._assert_not_deleting(catalog_id)

        # Reactivar vuelve a hacer ACTIVA una identidad (nombre y tabla): debe pasar por el MISMO control que crear (si no, un catalogo inactivo podia reactivarse junto a otro activo con su
        # mismo nombre o tabla y quedar duplicado). Una sola transaccion: CONTROL -> COMPROBAR -> UPDATE -> COMMIT. Nada se escribe si hay choque.
        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"

        try:
            self._run_identity_transaction(
                catalog_identity.reactivation_script(base),
                [bigquery.ScalarQueryParameter("catalogo_id", "STRING", catalog_id)],
            )
        except catalog_identity.CatalogIdentityConflict as conflict:
            # El mensaje de nombre/tabla nombra la identidad del catalogo que se intentaba reactivar (se lee solo en este camino de error).
            if conflict.code in (catalog_identity.CODE_NAME_EXISTS, catalog_identity.CODE_TABLE_EXISTS):
                row = self.get_catalog_any_status(catalog_id) or {}

                raise catalog_identity.conflict(conflict.code, row.get("nombre"), row.get("tabla_bigquery")) from conflict

            raise
        except GoogleAPICallError as error:
            if catalog_identity.NOT_REACTIVATABLE_MARK.lower() not in str(error).lower():
                raise

            # 0 filas puede ser que una aprobacion marcara la eliminacion en curso entre el precheck y este UPDATE (el WHERE ya no coincide): se vuelve a leer.
            self._assert_not_deleting(catalog_id)

            raise HTTPException(
                status_code=404,
                detail="Catalogo no encontrado o ya esta activo",
            ) from error

        return {
            "status": "ok",
            "message": "Catalogo reactivado correctamente",
            "catalogo_id": catalog_id,
        }

    def get_catalog_any_status(self, catalog_id: str) -> dict | None:
        # SELECT *: incluye `borrado_estado` (A-28) cuando la columna ya existe y sigue funcionando antes de migrarla.
        query = f"""
        SELECT *
        FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`
        WHERE catalogo_id = @catalog_id
        LIMIT 1
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "catalog_id", "STRING", catalog_id
                ),
            ]
        )

        rows = list(
            bigquery_service.client.query(
                query, job_config=job_config
            ).result()
        )

        if not rows:
            return None

        row = dict(rows[0].items())
        # SELECT * devuelve la columna tal cual (NULL en metadata anterior): el tipo efectivo se aplica aqui, igual que el COALESCE de las demas consultas.
        row["tipo_catalogo"] = catalog_type.effective_catalog_type(row)
        row["modo_vigencia"] = catalog_vigencia.effective_mode(row)

        return row

    @invalidates_metadata
    def request_permanent_deletion(
        self, catalog_id: str, actor_id: str
    ) -> dict:
        # `actor_id` es el `usuario_id` del usuario autenticado (nunca un email): el mismo identificador que la auditoria. Es metadata informativa, no participa en la autorizacion.
        require_actor(actor_id)

        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`
        SET
            borrado_solicitado = TRUE,
            borrado_solicitado_por = @actor_id,
            fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE catalogo_id = @catalog_id
          AND activo = FALSE
          AND borrado_solicitado IS NOT TRUE
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "catalog_id", "STRING", catalog_id
                ),
                bigquery.ScalarQueryParameter(
                    "actor_id", "STRING", actor_id
                ),
            ]
        )

        job = bigquery_service.client.query(
            query, job_config=job_config
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            # Inmutabilidad del solicitante: una solicitud pendiente nunca cambia de solicitante (ni siquiera por el mismo usuario). Para cambiarlo hay que rechazarla y crear otra.
            current = self.get_catalog_any_status(catalog_id)

            if current and current.get("borrado_solicitado"):
                raise CatalogIntegrityRejection(409, MSG_REQUEST_ALREADY_PENDING, "deletion_request_already_pending")

            raise HTTPException(
                status_code=400,
                detail=(
                    "El catalogo debe estar inactivo antes de "
                    "solicitar su borrado definitivo"
                ),
            )

        return {
            "status": "ok",
            "message": "Solicitud de borrado definitivo enviada",
            "catalogo_id": catalog_id,
        }

    def list_deletion_requests(self) -> list[dict]:
        """Solicitudes de borrado definitivo pendientes en TODAS las
        organizaciones (catalogos inactivos con borrado solicitado). Solo lectura;
        no se cachea para que el SUPER_ADMIN vea siempre el estado real."""

        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"
        requester_join, requester = self._requester_sql(base)

        query = f"""
        SELECT
            c.catalogo_id,
            c.organizacion_id,
            c.nombre,
            c.descripcion,
            c.tabla_bigquery,
            {requester} AS borrado_solicitado_por,
            c.fecha_actualizacion,
            o.nombre AS organizacion_nombre,
            o.codigo AS organizacion_codigo
        FROM `{base}.catalogos` c
        LEFT JOIN `{base}.organizaciones` o
          ON o.organizacion_id = c.organizacion_id
        {requester_join}
        WHERE c.activo = FALSE
          AND c.borrado_solicitado = TRUE
        ORDER BY c.fecha_actualizacion DESC
        """

        return bigquery_service.query_to_list(query)

    @invalidates_metadata
    def reject_permanent_deletion(self, catalog_id: str) -> dict:
        # Una eliminacion ya aprobada y en curso no se "rechaza": se termina (reintento) o se investiga.
        self._assert_not_deleting(catalog_id)

        query = f"""
        UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`
        SET
            borrado_solicitado = FALSE,
            borrado_solicitado_por = NULL,
            fecha_actualizacion = CURRENT_TIMESTAMP()
        WHERE catalogo_id = @catalog_id
          AND borrado_solicitado = TRUE
          AND borrado_estado IS NULL
        """

        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "catalog_id", "STRING", catalog_id
                ),
            ]
        )

        job = bigquery_service.client.query(
            query, job_config=job_config
        )

        job.result()

        if job.num_dml_affected_rows == 0:
            # 0 filas puede ser que una aprobacion marcara la eliminacion en curso entre el precheck y este UPDATE (el WHERE ya no coincide): se vuelve a leer.
            self._assert_not_deleting(catalog_id)

            raise HTTPException(
                status_code=404,
                detail="No hay solicitud de borrado pendiente para este catalogo",
            )

        return {
            "status": "ok",
            "message": "Catalogo movido a la papelera (se queda inactivo)",
            "catalogo_id": catalog_id,
        }

    @staticmethod
    def _is_self_approval(requester, approver_usuario_id: str, approver_email: str | None) -> bool:
        """El valor almacenado es el `usuario_id` (solicitudes nuevas) o un email (historicas). Un valor desconocido o ausente no bloquea."""

        if not isinstance(requester, str) or not requester.strip():
            return False

        stored = requester.strip()

        if stored == approver_usuario_id:
            return True

        return isinstance(approver_email, str) and bool(approver_email.strip()) and stored.casefold() == approver_email.strip().casefold()

    def _assert_not_deleting(self, catalog_id: str) -> None:
        catalog = self.get_catalog_any_status(catalog_id)

        if catalog and catalog.get("borrado_estado") in DELETE_IN_PROGRESS:
            raise DeleteInProgressError()

    def _set_delete_state(self, catalog_id: str, state: str) -> None:
        """Marca el avance de la eliminacion. Solo si la solicitud sigue vigente; 0 filas = conflicto (409)."""

        job = bigquery_service.client.query(
            f"""
            UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos`
            SET borrado_estado = @state, fecha_actualizacion = CURRENT_TIMESTAMP()
            WHERE catalogo_id = @catalog_id AND borrado_solicitado = TRUE
            """,
            job_config=bigquery.QueryJobConfig(query_parameters=[
                bigquery.ScalarQueryParameter("state", "STRING", state),
                bigquery.ScalarQueryParameter("catalog_id", "STRING", catalog_id),
            ]),
        )
        job.result()

        if job.num_dml_affected_rows == 0:
            raise DeleteInProgressError()

    @invalidates_users
    @invalidates_metadata
    def approve_permanent_deletion(
        self,
        catalog_id: str,
        delete_physical_table: bool,
        acknowledge_missing_table: bool = False,
        audit=None,
        trace: list | None = None,
        approver_usuario_id: str | None = None,
        approver_email: str | None = None,
    ) -> dict:
        """Eliminacion definitiva (A-28): segura, reintentable e idempotente. Orden en `deletion_plan`.

        Reglas: todo se resuelve en el servidor a partir de `catalog_id`; la propiedad A-06 se verifica de nuevo en
        CADA intento y justo antes del borrado; la fila principal de `catalogos` se borra al FINAL; una tabla ausente
        solo se acepta si hay constancia de la fase fisica (estado TABLE_DELETED) o si el SUPER_ADMIN lo confirma
        expresamente. No hay atomicidad entre BigQuery DDL/DML: la consistencia sale de la maquina de estados."""

        def step(name: str) -> None:
            if trace is not None:
                trace.append(name)

        def emit(action, **details) -> None:
            if audit is not None:
                audit(action, **details)

        step("resolver_catalogo")
        catalog = self.get_catalog_any_status(catalog_id)

        step("validar_solicitud")

        if not catalog or not catalog.get("borrado_solicitado"):
            raise HTTPException(
                status_code=400,
                detail="No hay solicitud de borrado pendiente para este catalogo",
            )

        if catalog.get("activo"):
            raise HTTPException(
                status_code=409,
                detail="El catalogo debe estar inactivo antes de eliminarlo definitivamente",
            )

        # Cuatro ojos (apagado por defecto): antes de cualquier cambio o borrado fisico. Solo restringe aprobar.
        if settings.four_eyes_delete_approval_enabled:
            require_actor(approver_usuario_id)        # sin identidad del aprobador no se puede comparar: falla cerrado

            if self._is_self_approval(catalog.get("borrado_solicitado_por"), approver_usuario_id, approver_email):
                raise CatalogIntegrityRejection(409, MSG_SELF_APPROVAL, "self_approval_not_allowed")

        # CAT-LOOKUP (P5): un catalogo origen con referencias entrantes no se elimina; se comprueba antes de marcar o borrar nada.
        from app.services.reference_key_service import guards_active as reference_guards_active, reference_key_service

        reference_keys = reference_guards_active()          # no depende del interruptor: con la metadata migrada, las protecciones siguen activas

        if reference_keys:
            step("validar_referencias_entrantes")
            reference_key_service.assert_catalog_deletable(catalog_id)

        if calculated_fields_enabled():
            step("validar_cruces_entrantes")
            self._assert_not_looked_up(catalog_id)

        state = catalog.get("borrado_estado") or None
        table_ref = self._table_ref(catalog)       # valida proyecto / dataset / tabla; nunca vienen del cliente
        physical = delete_physical_table is True
        table_dropped = False
        marked = state in DELETE_IN_PROGRESS

        def mark_deleting() -> None:
            nonlocal marked

            step("marcar_eliminando")

            if not marked:
                # CAT-LOOKUP etapa 2 (P5): con la metadata migrada, la marca DELETING de un catalogo involucrado en referencias se escribe bajo los controles y vuelve a comprobar,
                # ya con ellos, que no hay referencias entrantes (activas o no): una referencia creada despues de la comprobacion previa no queda huerfana.
                guard = reference_guard.catalog_state_guard(
                    catalog,
                    f"UPDATE `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.catalogos` SET borrado_estado = @state, fecha_actualizacion = CURRENT_TIMESTAMP() "
                    "WHERE catalogo_id = @catalog_id AND borrado_solicitado = TRUE",
                    organization_id=catalog.get("organizacion_id"), all_incoming=True,
                ) if reference_keys else None

                if guard is None:
                    self._set_delete_state(catalog_id, DELETE_STATE_DELETING)
                else:
                    try:
                        reference_guard.run_catalog_state(guard, [
                            bigquery.ScalarQueryParameter("state", "STRING", DELETE_STATE_DELETING), bigquery.ScalarQueryParameter("catalog_id", "STRING", catalog_id),
                        ], catalog.get("organizacion_id"))
                    except reference_guard.rk.ReferenceKeyRejection as rejection:
                        if rejection.code == reference_guard.rk.REFERENCE_TARGET_INVALID:
                            raise DeleteInProgressError() from rejection

                        raise

                marked = True

            emit("DELETE_CATALOG_STARTED", metadata={"delete_physical_table": physical, "resumed": state in DELETE_IN_PROGRESS})

        def missing_table_allowed() -> bool:
            # Evidencia de la fase fisica: estado TABLE_DELETED en una lectura FRESCA (otro intento pudo completarla).
            fresh = self.get_catalog_any_status(catalog_id) or {}

            return fresh.get("borrado_estado") == DELETE_STATE_TABLE_DELETED or acknowledge_missing_table is True

        if physical and state != DELETE_STATE_TABLE_DELETED:
            step("validar_propiedad")
            bq_table = self._fetch_table(table_ref)

            if bq_table is None:
                if not missing_table_allowed():
                    raise TableMissingError()
            elif not self._is_managed(bq_table, catalog):
                raise UnmanagedTableError()
            else:
                # E2: antes de marcar y de borrar (si falla, la solicitud queda como estaba): la tabla no se elimina sin la auditoria de sus altas con clave.
                keyed_audit.assure_before_drop(catalog, table_ref, bq_table, on_keyed=lambda: step("asegurar_auditoria"))

            mark_deleting()

            if bq_table is not None:
                step("revalidar_propiedad")
                bq_table = self._fetch_table(table_ref)

                if bq_table is not None and not self._is_managed(bq_table, catalog):
                    raise UnmanagedTableError()          # la tabla fue reemplazada entre intentos / pasos

                if bq_table is None and not missing_table_allowed():
                    raise TableMissingError()

                if bq_table is not None:
                    # Orden de dependencia: `__actual` (catalogo historico; se construye sobre `__calc` si existe, si no sobre la tabla), luego `__calc` (solo si es de este catalogo y la funcion esta
                    # encendida) y al final la tabla. Cada vista se elimina solo si es propia y una vista ausente no es un error. Si un DROP falla el estado sigue DELETING y el reintento continua.
                    self._drop_actual_view(catalog)
                    self._drop_reference_view(catalog)
                    self._drop_calculated_view(catalog)

                    step("eliminar_tabla")

                    try:
                        bigquery_service.client.delete_table(table_ref, not_found_ok=False)
                        table_dropped = True
                    except NotFound:
                        if not missing_table_allowed():      # desaparecio entre la verificacion y el borrado
                            raise TableMissingError()

                    step("marcar_tabla_eliminada")
                    emit("DELETE_CATALOG_TABLE_DELETED", metadata={"table_dropped": table_dropped})
                    self._set_delete_state(catalog_id, DELETE_STATE_TABLE_DELETED)
        elif not marked:
            mark_deleting()

        params = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("catalog_id", "STRING", catalog_id)]
        )
        base = f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}"

        step("eliminar_campos")
        bigquery_service.client.query(
            f"DELETE FROM `{base}.catalogos_campos` WHERE catalogo_id = @catalog_id", job_config=params
        ).result()

        bigquery_service.client.query(
            f"DELETE FROM `{base}.{FIELD_CONTROL_TABLE}` WHERE catalogo_id = @catalog_id", job_config=params
        ).result()

        if reference_keys:
            # §27: unico flujo que elimina una tabla de control de referencias, despues de la fase fisica y sin referencias entrantes (comprobado arriba).
            step("eliminar_control_referencia")
            reference_key_service.delete_catalog_controls(catalog_id, catalog.get("organizacion_id"), emit)

        # La fila principal, AL FINAL: mientras exista, un reintento puede localizar y validar lo que falte.
        step("eliminar_catalogo")
        bigquery_service.client.query(
            f"DELETE FROM `{base}.catalogos` WHERE catalogo_id = @catalog_id AND borrado_solicitado = TRUE", job_config=params
        ).result()

        return {
            "status": "ok",
            "message": "Catalogo eliminado definitivamente",
            "catalogo_id": catalog_id,
            "table_dropped": table_dropped,
        }

catalog_service = CatalogService()
