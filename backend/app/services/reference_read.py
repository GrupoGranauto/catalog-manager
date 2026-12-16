"""CAT-LOOKUP etapa 3: LECTURA de campos REFERENCIA (configuracion vigente, forma de las filas, opciones del selector y referencias entrantes). Solo consultas SELECT.

Con REFERENCE_KEYS_ENABLED apagado o la metadata sin migrar no se hace ninguna consulta adicional: las lecturas muestran solo la llave, como antes.
La configuracion se revalida contra el origen (organizacion, proyecto, allowlist, region, llave declarada y presentacion) antes de servir la vista: si no se cumple, 409 y no se sirve nada del origen.
"""

import base64
import binascii
import json
import logging
import sys
import threading

from fastapi import HTTPException
from google.cloud import bigquery

from app.services import reference_control as rc
from app.services import reference_dimensions
from app.services import reference_guard as rg
from app.services import reference_keys as rk
from app.services import reference_view as rv
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import MAX_SEARCH_LENGTH, OP_REFERENCE_KEY, OP_REFERENCE_OPTIONS, build_job_config
from app.services.reference_key_service import enabled as switch_enabled, reference_key_service, require_enabled, schema_present
from app.utils import parallel
from app.utils.cache import metadata_cache
from app.utils.sql_identifiers import quote_column, table_ref as compose_table_ref

logger = logging.getLogger(__name__)

OPTIONS_DEFAULT_LIMIT = 20
OPTIONS_MAX_LIMIT = 50
MAX_CURSOR_LENGTH = 2000


def enabled() -> bool:
    """Funcion encendida Y metadata migrada. Apagada no se consulta nada."""

    return switch_enabled() and schema_present()


def _p(name: str, value, kind: str = "STRING"):
    return bigquery.ScalarQueryParameter(name, kind, value)


def _query(sql: str, parameters: list, operation: str = OP_REFERENCE_KEY, **labels) -> list[dict]:
    rows = bigquery_service.client.query(sql, job_config=build_job_config(operation, query_parameters=parameters, **labels)).result()

    return [dict(row.items()) for row in rows]


# --- configuracion ------------------------------------------------------------------------------------------------------------


def reference_fields(catalog_id: str) -> list[dict]:
    """Campos del catalogo con contrato `referencia`, activos o no (los inactivos solo sirven para retirar una vista que ya no se necesita). Se cachea con la metadata."""

    key = ("reference_fields", catalog_id)
    hit, value = metadata_cache.get(key)

    if hit:
        return [dict(field) for field in value]

    generation = metadata_cache.generation          # una invalidacion durante la lectura impide guardar un resultado viejo
    rows = _query(
        f"""
        SELECT campo_id, nombre_campo, tipo, activo, orden, TO_JSON_STRING(referencia) AS referencia
        FROM `{rc.metadata_base()}.catalogos_campos`
        WHERE catalogo_id = @catalogo_id AND referencia IS NOT NULL
        ORDER BY orden, campo_id
        """,
        [_p("catalogo_id", catalog_id)],
        catalog_id=catalog_id,
    )
    fields = [row for row in rows if row.get("referencia") not in (None, "", "null")]
    metadata_cache.set_if_current(key, [dict(field) for field in fields], generation)

    return fields


def key_marks(catalog_id: str) -> dict:
    """{campo_id: True (llave declarada) | False (reservada)} de los campos activos del catalogo. Se cachea con la metadata. Solo la interfaz de configuracion la necesita (esquema para ADMIN)."""

    key = ("reference_key_marks", catalog_id)
    hit, value = metadata_cache.get(key)

    if hit:
        return dict(value)

    generation = metadata_cache.generation
    rows = _query(
        f"""
        SELECT campo_id, clave_referencia
        FROM `{rc.metadata_base()}.catalogos_campos`
        WHERE catalogo_id = @catalogo_id AND activo = TRUE AND clave_referencia IS NOT NULL
        """,
        [_p("catalogo_id", catalog_id)],
        catalog_id=catalog_id,
    )
    marks = {row["campo_id"]: row["clave_referencia"] is True for row in rows}
    metadata_cache.set_if_current(key, dict(marks), generation)

    return marks


def warm(catalog_id: str):
    """CL-10: adelanta, en paralelo con la lectura del catalogo (que va primero y no depende de esto), la comprobacion de metadata migrada y los campos REFERENCIA del destino. Solo lecturas que la
    resolucion hara de todos modos (misma consulta, antes); con la funcion apagada no se lanza nada. Devuelve la lectura diferida (quien la lanza debe llamar a `wait()`), o None."""

    if not switch_enabled():
        return None

    def task():
        if schema_present():
            _attempt(reference_fields, catalog_id)

    return parallel.submit(task)


def has_reference_fields(catalog_id: str) -> bool:
    return enabled() and bool(reference_fields(catalog_id))


def _outdated(reason: str) -> rk.ReferenceKeyRejection:
    """409 sin detalle del origen (lo recibe tambien un lector que no tiene acceso a el): el motivo queda solo en el registro del servidor."""

    logger.warning("reference_view_outdated reason=%s", reason)          # sin ids, nombres ni valores

    return rk.ReferenceKeyRejection(rk.REFERENCE_VIEW_OUTDATED)


def fan_out(*fns):
    """Lecturas INDEPENDIENTES a la vez (PERF-3). Desde una tarea del pool se ejecutan en serie: ninguna tarea del pool lanza otras (sin bloqueos por agotamiento)."""

    if threading.current_thread().name.startswith("perf3-read"):
        return [fn() for fn in fns]

    return parallel.gather(*fns)


def _attempt(fn, *args):
    """Resultado de `fn` o la excepcion que lanzo (para lecturas especulativas cuyo error solo importa si la metadata esta migrada)."""

    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        return sys.exc_info()[1]


class _Batch:
    """Lo que la resolucion necesita de TODOS los origenes de un destino, leido por lote (CL-10, M2): estados de catalogo, campos y allowlist, una consulta cada uno, sin importar cuantas
    referencias tenga el destino, y a la vez (con las tablas del destino y de los origenes en una segunda ronda). Sin esto cada referencia hacia 3 consultas seguidas (1 + 3N en frio)."""

    def __init__(self, destination: dict, fields: list[dict], table):
        from app.services.catalog_dataset_service import catalog_dataset_service
        from app.services.catalog_service import catalog_service

        ids = []

        for field in fields:
            try:
                ids.append(rk.validate_contract(field["referencia"])["catalogo_id"])
            except HTTPException:
                continue          # un contrato ilegible se rechaza en `_resolve`, con el mismo 409

        self.table = table
        self.states, self.fields, self._allowlist = fan_out(
            lambda: reference_key_service._catalog_states(ids),
            lambda: reference_key_service._fields_many(ids),
            lambda: catalog_dataset_service.load_allowlist(destination["organizacion_id"]),
        )
        refs = []

        for state in self.states.values():
            try:
                refs.append(catalog_service._table_ref(state))
            except HTTPException:
                continue          # identificador invalido: `_resolve` lo vuelve a intentar y rechaza

        refs = sorted(set(refs))
        self.tables = dict(zip(refs, fan_out(*[lambda ref=ref: catalog_service._fetch_table(ref) for ref in refs]))) if refs else {}

    def allowlist(self) -> list:
        return self._allowlist

    def origin_table(self, ref: str):
        from app.services.catalog_service import catalog_service

        return self.tables[ref] if ref in self.tables else catalog_service._fetch_table(ref)


def _resolve(destination: dict, field: dict, batch: "_Batch | None" = None) -> rv.ReferenceSpec:
    """Revalida un campo REFERENCIA contra el estado ACTUAL de su origen. `batch`: lecturas ya hechas por lote; sin el, se leen aqui (una referencia suelta, p. ej. el selector)."""

    from app.services import catalog_vigencia
    from app.services.catalog_service import catalog_service

    try:
        contract = rk.validate_contract(field["referencia"])
        origin = reference_key_service._catalog_state(contract["catalogo_id"]) if batch is None else batch.states[contract["catalogo_id"]]
    except (HTTPException, KeyError):
        raise _outdated("origin_not_found") from None

    if origin.get("organizacion_id") != destination.get("organizacion_id"):
        raise _outdated("origin_not_found")

    if origin.get("proyecto_bigquery") != destination.get("proyecto_bigquery"):
        raise _outdated("other_project")

    if not rg._dataset_allowed(destination, origin, None if batch is None else batch.allowlist()):
        raise _outdated("dataset_not_allowed")

    if not rg.same_region(destination, origin):
        raise _outdated("other_region")

    if origin.get("activo") is not True or origin.get("borrado_estado"):
        raise _outdated("origin_inactive")

    origin_fields = reference_key_service._fields(origin["catalogo_id"]) if batch is None else batch.fields.get(origin["catalogo_id"], [])
    fields = {item["campo_id"]: item for item in origin_fields if item.get("activo") is True}
    key = fields.get(contract["campo_llave_id"])
    shown = fields.get(contract["campo_presentacion_id"])
    tipo = str(field["tipo"]).upper()

    if key is None or key.get("clave_referencia") is not True or str(key["tipo"]).upper() != tipo:
        raise _outdated("key_not_declared")

    if shown is None or shown.get("calculo") or str(shown.get("tipo", "")).upper() == "IMAGEN":
        raise _outdated("presentation_invalid")

    origin_ref = catalog_service._table_ref(origin)
    table = catalog_service._fetch_table(origin_ref) if batch is None else batch.origin_table(origin_ref)

    if table is None:
        raise _outdated("origin_table_missing")

    columns = catalog_service._physical_types(table)

    if str(key["nombre_campo"]).upper() not in columns or str(shown["nombre_campo"]).upper() not in columns:
        raise _outdated("origin_column_missing")

    historic = catalog_vigencia.is_historic(origin)

    return rv.ReferenceSpec(
        campo_id=field["campo_id"],
        field_name=field["nombre_campo"],
        tipo=tipo,
        origin=rg.Origin(
            contract["catalogo_id"],
            compose_table_ref(origin["proyecto_bigquery"], origin["dataset_bigquery"], origin["tabla_bigquery"]),
            key["campo_id"],
            quote_column(key["nombre_campo"]),
            tipo,
            historic,
            False if historic else "_ACTIVO" in columns,
        ),
        presentation=shown["nombre_campo"],
        presentation_tipo=str(shown["tipo"]).upper(),
    )


def specs(catalog: dict) -> list[rv.ReferenceSpec]:
    """Referencias que la vista `__ref` del catalogo resuelve HOY: campos activos cuyo destino ya tiene la columna fisica (los pendientes de «Actualizar tabla» siguen sin resolver y no bloquean la
    lectura). Sin referencias, o con la funcion apagada, lista vacia. 409 REFERENCE_VIEW_OUTDATED si un origen ya no cumple el contrato."""

    from app.services.catalog_service import catalog_service

    if not enabled():
        return []

    if not switch_enabled():
        return []

    catalog_id = catalog["catalogo_id"]
    key = ("reference_specs", catalog_id)
    hit, value = metadata_cache.get(key)

    if hit:
        return list(value)

    # UN SOLO VUELO por catalogo: las lecturas simultaneas en frio esperan a la primera y reutilizan su resultado (sin multiplicar consultas de metadata).
    with _flight_lock(catalog_id):
        hit, value = metadata_cache.get(key)

        if hit:
            return list(value)

        generation = metadata_cache.generation          # una invalidacion durante el calculo impide guardar un resultado viejo

        # Primera ronda (lecturas independientes, a la vez): que la metadata este migrada, los campos REFERENCIA y la tabla del destino. Si la metadata no esta migrada la consulta de campos
        # (especulativa) falla y su error se descarta: sin referencias que resolver.
        present, speculative, table = fan_out(schema_present, lambda: _attempt(reference_fields, catalog_id), lambda: catalog_service._fetch_table(catalog_service._table_ref(catalog)))

        if not present:
            return []

        if isinstance(speculative, BaseException):
            raise speculative

        active = [field for field in speculative if field.get("activo") is True]

        if not active:
            metadata_cache.set_if_current(key, (), generation)

            return []

        batch = _Batch(catalog, active, table)

        if batch.table is None:
            return []

        physical = catalog_service._physical_types(batch.table)
        pending = [field for field in active if field["nombre_campo"].upper() in physical]
        resolved = [_resolve(catalog, field, batch) for field in pending]
        metadata_cache.set_if_current(key, tuple(resolved), generation)

        return resolved


_FLIGHT_LOCKS: dict[str, threading.Lock] = {}
_FLIGHT_GUARD = threading.Lock()


def _flight_lock(catalog_id: str) -> threading.Lock:
    with _FLIGHT_GUARD:
        return _FLIGHT_LOCKS.setdefault(catalog_id, threading.Lock())


# --- forma de las filas -------------------------------------------------------------------------------------------------------


def shape_rows(rows: list[dict], resolved) -> list[dict]:
    """Mueve las columnas internas `_ref_*` a `_referencias = {CAMPO: {presentacion, estado}}`. Sin referencias las filas no cambian."""

    if not resolved:
        return rows

    for row in rows:
        values = {}

        for spec in resolved:
            state = row.pop(rv.state_column(spec.field_name), None)
            label = row.pop(rv.label_column(spec.field_name), None)
            values[spec.field_name] = {"presentacion": label if state == rv.STATE_OK else None, "estado": state}

        row["_referencias"] = values

    return rows


def annotate_fields(fields: list[dict], resolved) -> list[dict]:
    """Copia de `fields` en la que cada campo REFERENCIA resuelto declara su columna de presentacion (para busqueda y filtros)."""

    if not resolved:
        return fields

    by_name = {spec.field_name.upper(): spec for spec in resolved}
    out = []

    for field in fields:
        spec = by_name.get(field["nombre_campo"].upper())
        out.append(field if spec is None else {**field, "_presentacion": {"columna": rv.label_column(spec.field_name), "tipo": spec.presentation_tipo}})

    return out


def mark_schema_fields(catalog_id: str, fields: list[dict]) -> list[dict]:
    """Esquema: marca los campos REFERENCIA (`es_referencia`) y adjunta su contrato (que la capa de visibilidad solo deja pasar a ADMIN y SUPER_ADMIN). Sin referencias o con la funcion apagada, igual."""

    if not enabled():
        return fields

    contracts = {}

    for field in reference_fields(catalog_id):
        try:
            contracts[field["campo_id"]] = rk.validate_contract(field["referencia"])
        except rk.ReferenceKeyRejection:
            contracts[field["campo_id"]] = None          # contrato ilegible: se marca, sin exponer nada

    marks = key_marks(catalog_id)

    if not contracts and not marks:
        return fields

    out = []

    for field in fields:
        if field["campo_id"] in contracts:
            field = {**field, "es_referencia": True, "referencia": contracts[field["campo_id"]]}

        if field["campo_id"] in marks:
            field = {**field, "clave_referencia": marks[field["campo_id"]]}          # True = llave declarada; False = reservada (solo ADMIN y SUPER_ADMIN la ven)

        out.append(field)

    return out


# --- exportacion e importacion ------------------------------------------------------------------------------------------------


def export_fields(catalog: dict, fields: list[dict]) -> list[dict]:
    """Columnas del ARCHIVO: tras cada campo REFERENCIA resuelto, su presentacion y su estado. Sin referencias, `fields` tal cual."""

    by_name = {spec.field_name.upper(): spec for spec in specs(catalog)}

    if not by_name:
        return fields

    out = []

    for field in fields:
        out.append(field)
        spec = by_name.get(field["nombre_campo"].upper())

        if spec is not None:
            out.append({"nombre_campo": rv.presentation_header(field["nombre_campo"]), "tipo": spec.presentation_tipo})
            out.append({"nombre_campo": rv.state_header(field["nombre_campo"]), "tipo": "STRING"})

    return out


def export_selection(resolved, field_names) -> list[tuple[str, str]]:
    """[(columna de la vista, cabecera del archivo)] de las referencias incluidas en la exportacion."""

    wanted = {str(name).upper(): name for name in field_names}
    out = []

    for spec in resolved:
        name = wanted.get(spec.field_name.upper())

        if name is not None:
            out.append((rv.label_column(spec.field_name), rv.presentation_header(name)))
            out.append((rv.state_column(spec.field_name), rv.state_header(name)))

    return out


def reference_names(catalog_id: str) -> frozenset:
    """Nombres de los campos REFERENCIA activos (para ignorar sus columnas derivadas al importar). Funcion apagada: ninguno."""

    if not enabled():
        return frozenset()

    return frozenset(field["nombre_campo"] for field in reference_fields(catalog_id) if field.get("activo") is True)


# --- opciones del selector ----------------------------------------------------------------------------------------------------


def encode_cursor(label: str, key: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([label, key], ensure_ascii=False).encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[str, str]:
    """Cursor opaco -> (presentacion de orden, llave). Cualquier otra cosa es 400; sus valores solo viajan como parametros."""

    try:
        if len(cursor) > MAX_CURSOR_LENGTH:
            raise ValueError("largo")

        value = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8"))

        if not (isinstance(value, list) and len(value) == 2 and all(isinstance(item, str) for item in value)):
            raise ValueError("forma")
    except (ValueError, UnicodeError, binascii.Error):
        raise HTTPException(status_code=400, detail="El cursor no es valido") from None

    return value[0], value[1]


def options_sql(spec: rv.ReferenceSpec, *, search: bool, after: bool) -> str:
    """Llaves UNICAS y vigentes del origen con su presentacion, ordenadas por (presentacion, llave). Solo parametros para los valores."""

    origin = spec.origin
    key = origin.key("o")
    active = origin.active("o")
    column = f"o.{origin.key_column}"
    shown = f"o.{quote_column(spec.presentation)}"
    conditions = ["n = 1", "v = 1"]

    if search:
        conditions.append("(STRPOS(LOWER(llave_texto), @q) > 0 OR STRPOS(LOWER(orden), @q) > 0)")

    if after:
        conditions.append("(orden > @after_label OR (orden = @after_label AND llave_texto > @after_key))")

    return f"""
    WITH agrupadas AS (
      SELECT {key} AS k,
             COUNT(DISTINCT {origin.entity('o')}) AS n,
             COUNTIF({active}) AS v,
             MIN(IF({active}, {column}, NULL)) AS llave,
             MIN(IF({active}, {shown}, NULL)) AS presentacion
      FROM `{origin.table}` AS o
      WHERE {key} IS NOT NULL
      GROUP BY k
    ),
    opciones AS (
      SELECT llave, presentacion, n, v, CAST(llave AS STRING) AS llave_texto, IFNULL(CAST(presentacion AS STRING), '') AS orden
      FROM agrupadas
    )
    SELECT llave, presentacion, llave_texto, orden
    FROM opciones
    WHERE {" AND ".join(conditions)}
    ORDER BY orden, llave_texto
    LIMIT @page_limit
    """


def options(catalog: dict, campo_id: str, q: str | None = None, limit: int | None = None, cursor: str | None = None) -> dict:
    """Una pagina de opciones del selector de un campo REFERENCIA del catalogo destino. No exige acceso al origen y no expone nada mas que llave y presentacion."""

    from app.services.catalog_service import catalog_service

    require_enabled()

    if not schema_present():
        raise HTTPException(status_code=404, detail="Campo de referencia no encontrado")

    field = next((item for item in reference_fields(catalog["catalogo_id"]) if item["campo_id"] == campo_id and item.get("activo") is True), None)

    if field is None:
        raise HTTPException(status_code=404, detail="Campo de referencia no encontrado")

    size = OPTIONS_DEFAULT_LIMIT if limit is None else limit

    if not 1 <= size <= OPTIONS_MAX_LIMIT:
        raise HTTPException(status_code=400, detail=f"limit debe estar entre 1 y {OPTIONS_MAX_LIMIT}")

    needle = (q or "").strip().lower()

    if len(needle) > MAX_SEARCH_LENGTH:
        raise HTTPException(status_code=400, detail=f"La busqueda no puede pasar de {MAX_SEARCH_LENGTH} caracteres")

    after = decode_cursor(cursor) if cursor else None
    spec = _resolve(catalog, field)
    parameters = [_p("page_limit", size + 1, "INT64")]

    if needle:
        parameters.append(_p("q", needle))

    if after:
        parameters += [_p("after_label", after[0]), _p("after_key", after[1])]

    rows = list(catalog_service._run_data_query(
        options_sql(spec, search=bool(needle), after=bool(after)),
        build_job_config(OP_REFERENCE_OPTIONS, query_parameters=parameters, catalog_id=catalog["catalogo_id"]),
    ))
    found = [dict(row.items()) for row in rows]
    page = found[:size]

    return {
        "data": [{"llave": row["llave"], "presentacion": row["presentacion"]} for row in page],
        "siguiente": encode_cursor(page[-1]["orden"], page[-1]["llave_texto"]) if len(found) > size else None,
    }


# --- referencias entrantes ----------------------------------------------------------------------------------------------------


def incoming_references(catalog: dict) -> dict:
    """Campos de OTROS catalogos de la misma organizacion que apuntan a este (activos o no: un campo desactivado conserva sus datos)."""

    if not schema_present():
        return {"total": 0, "data": []}

    base = rc.metadata_base()
    rows = _query(
        f"""
        SELECT c.catalogo_id, c.nombre, f.campo_id, f.nombre_campo, f.activo
        FROM `{base}.catalogos_campos` f
        JOIN `{base}.catalogos` c ON c.catalogo_id = f.catalogo_id
        WHERE f.referencia IS NOT NULL AND JSON_VALUE(f.referencia, '$.catalogo_id') = @catalogo_id AND c.organizacion_id = @organizacion_id
        ORDER BY c.nombre, f.nombre_campo
        """,
        [_p("catalogo_id", catalog["catalogo_id"]), _p("organizacion_id", catalog["organizacion_id"])],
        catalog_id=catalog["catalogo_id"],
    )
    data = [{name: row.get(name) for name in ("catalogo_id", "nombre", "campo_id", "nombre_campo", "activo")} for row in rows]

    response = {"total": len(data), "data": data}
    consumers = reference_dimensions.consumer_counts(catalog["catalogo_id"])

    # CL-F5: solo cuando hay consumidores con datos publicados; sin ellos la respuesta es la de siempre. Solo nombres de consumidor y conteos (nunca datos).
    if consumers:
        response["consumidores"] = [{"nombre": name, "total": count} for name, count in sorted(consumers.items())]

    return response
