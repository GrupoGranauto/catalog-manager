"""CAT-LOOKUP, etapa 2: escrituras protegidas por las tablas de control (ADR-LK-001, P1-P9, §14 CL-F1/CL-F3/CL-F4, §26, §27).

Que protege
  * ORIGEN (catalogo con llave de referencia declarada o reservada): unicidad de la llave entre activos e inactivos, reservas permanentes (ningun valor pasa a otra entidad), maximo de
    50 000 registros activos al dar de alta, llave obligatoria mientras este declarada, sin borrado fisico ordinario (P4), sin cambiar ni cerrar una llave referenciada (409 REFERENCE_IN_USE).
  * DESTINO (catalogo con campos REFERENCIA): cada valor escrito existe exactamente una vez en el origen (REFERENCE_KEY_NOT_FOUND / REFERENCE_KEY_CONFLICT), corresponde a un registro activo
    (REFERENCE_KEY_INACTIVE) y la llave del origen sigue declarada.
  * Toda comprobacion ocurre DENTRO de la misma transaccion que escribe, despues de tomar las tablas de control de TODOS los catalogos afectados (el propio y cada origen) en orden ascendente
    (CL-F1). La configuracion leida al planificar se vuelve a comparar dentro de la transaccion (huella de `catalogos_campos`): si cambio, REFERENCE_CONFIG_CHANGED y nada escrito.
  * Un catalogo sin llave, sin campos REFERENCIA y sin referencias entrantes conserva su camino de siempre (ninguna transaccion ni consulta extra salvo la lectura del plan).

Activo sin depender del interruptor: las protecciones se aplican si la metadata esta migrada (`guards_active`), aunque REFERENCE_KEYS_ENABLED este apagado.

E2 (CL-F4): el script completo es el job; en modo con clave lo envia record_idempotency con su `job_id` determinista y SIN reintento en la misma peticion (un aborto se informa como 409
CATALOG_BUSY y el cliente repite con la misma clave). Sin clave, `execute` reintenta hasta 3 veces con espera aleatoria (los jobs sin clave no tienen identidad que preservar).

Cada script lleva en su primera linea un comentario `-- cm_ref_plan {...}` con la ESTRUCTURA de los pasos (tablas, columnas, nombres de parametros y codigos; nunca valores). Sirve para que E2
reconozca la tabla destino del alta y para que las pruebas simuladas reproduzcan la semantica. El SQL de cada paso se genera desde la misma estructura.
"""

import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
import random
import re
import time
from dataclasses import dataclass, field, replace

from fastapi import HTTPException
from google.api_core.exceptions import GoogleAPICallError
from google.cloud import bigquery

from app.services import reference_control as rc
from app.services import reference_keys as rk
from app.services import temporal_versions
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_REFERENCE_KEY, build_job_config
from app.utils import parallel
from app.utils.sql_identifiers import quote_column, table_ref as compose_table_ref

logger = logging.getLogger(__name__)

PLAN_MARK = "-- cm_ref_plan "
TXN_LABEL = "cm_txn"                       # etiqueta de los jobs que son una transaccion protegida (E2 los reconoce como escritores)
RESERVATIONS_TABLE = "catalog_reference_reservations"
PROTECTED = "PROTEGIDO"                    # catalogos.proteccion_estado: toda escritura de registros va bajo el control del catalogo
ACTIVATING = "ACTIVANDO"                   # transicion: escrituras rechazadas hasta completar la barrera
# Fecha de NEGOCIO (America/Hermosillo), la misma de `<tabla>__actual` y del motor historico; nunca la fecha UTC de BigQuery.
TODAY = f"CURRENT_DATE('{temporal_versions.TIMEZONE}')"
# EN VIGOR HOY (referenciable): la version ya inicio y no ha cerrado. La usan la escritura de referencias, la vista `__ref` y el selector.
HISTORIC_ACTIVE = "({a}.`_vigencia_desde` <= " + TODAY + " AND ({a}.`_vigencia_hasta` IS NULL OR " + TODAY + " < {a}.`_vigencia_hasta`))"
# NO CERRADA (en vigor o programada): solo para el maximo de registros del origen, que tambien cuenta las entidades que aun no inician.
HISTORIC_OPEN = "({a}.`_vigencia_hasta` IS NULL OR " + TODAY + " < {a}.`_vigencia_hasta`)"


# --- plan ----------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class KeyField:
    campo_id: str
    nombre_campo: str
    tipo: str
    declared: bool                          # TRUE = declarada; FALSE = retirada pero reservada
    orden: int = 0                          # posicion configurada en el catalogo (H-ORDEN)


@dataclass(frozen=True)
class Origin:
    catalogo_id: str
    table: str
    key_campo_id: str | None                # None: la llave del origen ya no esta declarada (los valores nuevos se rechazan)
    key_column: str | None
    key_tipo: str | None
    historic: bool
    has_active_column: bool

    def entity(self, alias: str) -> str:
        return f"{alias}.`_entidad_id`" if self.historic else f"{alias}.registro_id"

    def active(self, alias: str) -> str:
        if self.historic:
            return HISTORIC_ACTIVE.format(a=alias)

        return f"COALESCE({alias}.`_activo`, TRUE)" if self.has_active_column else "TRUE"

    def not_closed(self, alias: str) -> str:
        """Registros que ocupan cupo en el origen: en un Normal, los activos; en un Historico, los no cerrados."""

        return HISTORIC_OPEN.format(a=alias) if self.historic else self.active(alias)

    def key(self, alias: str) -> str:
        return rk.sql_reservation_key(f"{alias}.{self.key_column}", self.key_tipo)


@dataclass(frozen=True)
class RefField:
    campo_id: str
    nombre_campo: str
    tipo: str
    origin: Origin
    orden: int = 0


@dataclass(frozen=True)
class Incoming:
    catalogo_id: str
    campo_id: str
    table: str
    column: str
    tipo: str
    destination: dict = field(default_factory=dict)
    name: str = ""
    active: bool = True


@dataclass
class Plan:
    catalog: dict
    key: KeyField | None
    refs: list[RefField]
    incoming: list[Incoming]
    fingerprint: str
    historic: bool
    has_active_column: bool
    state: dict = field(default_factory=dict)  # estado FRESCO de la fila del catalogo (parte de la huella)

    @property
    def protected(self) -> bool:
        return self.state.get("proteccion_estado") == PROTECTED

    @property
    def retains(self) -> bool:
        """Normal con «conservar bajas»: sin borrado fisico y sin edicion de inactivos."""

        return not self.historic and self.state.get("conserva_bajas") is True

    @property
    def guards_inactive(self) -> bool:
        return not self.historic and self.has_active_column

    @property
    def catalog_id(self) -> str:
        return self.catalog["catalogo_id"]

    @property
    def involved(self) -> bool:
        """ADR-LK-002: un catalogo en MODO PROTEGIDO escribe siempre bajo su control, tenga o no llave todavia (asi la primera declaracion queda serializada con toda escritura)."""

        return self.protected or self.key is not None or bool(self.refs) or bool(self.incoming)

    @property
    def table(self) -> str:
        return compose_table_ref(self.catalog["proyecto_bigquery"], self.catalog["dataset_bigquery"], self.catalog["tabla_bigquery"])

    def controls(self) -> list[rc.Control]:
        ids = {self.catalog_id} | {ref.origin.catalogo_id for ref in self.refs}

        return [rc.control_for(rc.SCOPE_CATALOG, identifier) for identifier in sorted(ids)]

    def as_origin(self) -> Origin:
        return Origin(
            self.catalog_id, self.table, self.key.campo_id if self.key else None, quote_column(self.key.nombre_campo) if self.key else None,
            self.key.tipo if self.key else None, self.historic, self.has_active_column,
        )


def _base() -> str:
    return rc.metadata_base()


def _where(base: str) -> str:
    """Filas de metadata que definen el plan de escritura de `@ref_catalogo_id`: su llave y sus campos REFERENCIA, las referencias ENTRANTES (activas o no) y la llave de cada origen."""

    return (
        "((f.catalogo_id = @ref_catalogo_id AND (f.clave_referencia IS NOT NULL OR f.referencia IS NOT NULL))"
        " OR (f.referencia IS NOT NULL AND JSON_VALUE(f.referencia, '$.catalogo_id') = @ref_catalogo_id)"
        " OR (f.clave_referencia IS NOT NULL AND f.catalogo_id IN ("
        f"SELECT JSON_VALUE(r.referencia, '$.catalogo_id') FROM `{base}.catalogos_campos` r WHERE r.catalogo_id = @ref_catalogo_id AND r.referencia IS NOT NULL)))"
    )


_STATE_COLUMNS = ("activo", "borrado_estado", "modo_vigencia", "conserva_bajas", "proteccion_estado", "proyecto_bigquery", "dataset_bigquery", "tabla_bigquery")


def _state_struct() -> str:
    return "STRUCT(" + ", ".join(f"c.{name}" for name in _STATE_COLUMNS) + ")"


def fingerprint_sql(base: str | None = None) -> str:
    """Huella de lo que decide el plan de escritura: las filas de referencias y el ESTADO del catalogo (activo, eliminacion, vigencia, bajas, modo protegido, tabla; sin fechas).
    La MISMA expresion se evalua al planificar y dentro de la transaccion."""

    base = base or _base()

    return (
        "CONCAT("
        "(SELECT IFNULL(TO_JSON_STRING(ARRAY_AGG(STRUCT(f.catalogo_id, f.campo_id, f.nombre_campo, f.tipo, f.activo, f.clave_referencia, TO_JSON_STRING(f.referencia) AS referencia)"
        f" ORDER BY f.catalogo_id, f.campo_id)), '[]') FROM `{base}.catalogos_campos` f WHERE {_where(base)}), "
        f"(SELECT IFNULL(TO_JSON_STRING(ARRAY_AGG({_state_struct()} ORDER BY c.catalogo_id)), '[]') FROM `{base}.catalogos` c WHERE c.catalogo_id = @ref_catalogo_id))"
    )


def guards_active() -> bool:
    from app.services.reference_key_service import guards_active as active

    return active()


_seen_tables: ContextVar[dict | None] = ContextVar("cm_ref_seen_tables", default=None)


@contextmanager
def record_tables():
    """Anota las tablas fisicas que lee el plan DENTRO de este bloque (`{ref: tabla o None}`), para que las comprobaciones previas de la MISMA peticion no repitan el `get_table`.
    No es una cache entre peticiones; un error de lectura no se anota."""

    seen: dict = {}
    token = _seen_tables.set(seen)

    try:
        yield seen
    finally:
        _seen_tables.reset(token)


def _has_column(catalog: dict, name: str) -> bool:
    """Solo «la tabla no existe» (`_fetch_table` -> None) significa que no hay columna. Cualquier otro fallo impide saber si hay registros inactivos: NO se escribe."""

    from app.services.catalog_service import catalog_service

    try:
        ref = catalog_service._table_ref(catalog)
        table = catalog_service._fetch_table(ref)
    except Exception as error:  # noqa: BLE001
        logger.error("reference_state_unavailable error=%s", type(error).__name__)          # sin ids ni valores
        raise rk.ReferenceKeyRejection(rk.REFERENCE_STATE_UNAVAILABLE) from error

    seen = _seen_tables.get()

    if seen is not None:
        seen[ref] = table

    return table is not None and name.upper() in catalog_service._physical_types(table)


def _presentation_pending(catalog: dict, key_name: str, shown_name: str) -> bool:
    """La tabla fisica del origen ya tiene la LLAVE pero todavia no la columna de presentacion (falta «Actualizar tabla»). No poder leerla impide decidir."""

    from app.services.catalog_service import catalog_service

    try:
        table = catalog_service._fetch_table(catalog_service._table_ref(catalog))
    except Exception as error:  # noqa: BLE001
        logger.error("reference_state_unavailable error=%s", type(error).__name__)          # sin ids ni valores
        raise rk.ReferenceKeyRejection(rk.REFERENCE_STATE_UNAVAILABLE) from error

    if table is None:
        return False

    columns = catalog_service._physical_types(table)

    return key_name.upper() in columns and shown_name.upper() not in columns


def _is_historic(catalog: dict) -> bool:
    from app.services import catalog_vigencia

    return catalog_vigencia.is_historic(catalog)


def plan_for(catalog: dict) -> Plan | None:
    """Plan de escritura del catalogo, o None si la metadata no esta migrada. Lectura FRESCA (sin cache): la huella se vuelve a comprobar dentro de la transaccion.
    Un catalogo en transicion (ACTIVANDO) rechaza TODA escritura que pida su plan (409 REFERENCE_PROTECTION_PENDING)."""

    if not guards_active():
        return None

    base = _base()
    catalog_id = catalog["catalogo_id"]
    rows = list(bigquery_service.client.query(
        f"SELECT {fingerprint_sql(base)} AS fp, ARRAY(SELECT AS STRUCT f.catalogo_id, f.campo_id, f.nombre_campo, f.tipo, f.activo, f.clave_referencia, f.orden, "
        f"TO_JSON_STRING(f.referencia) AS referencia FROM `{base}.catalogos_campos` f WHERE {_where(base)}) AS campos, "
        f"(SELECT AS STRUCT {', '.join(f'c.{name}' for name in _STATE_COLUMNS)} FROM `{base}.catalogos` c WHERE c.catalogo_id = @ref_catalogo_id LIMIT 1) AS state",
        job_config=build_job_config(OP_REFERENCE_KEY, query_parameters=[_p("ref_catalogo_id", catalog_id)], catalog_id=catalog_id),
    ).result())
    head = dict(rows[0].items()) if rows else {"fp": "[]", "campos": []}
    state = dict(head.get("state") or {})

    if state.get("proteccion_estado") == ACTIVATING:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_PROTECTION_PENDING)

    # H-ORDEN: la consulta no garantiza orden; sin esto el primer error dependia de como llegaran las filas.
    fields = sorted((dict(row) for row in (head.get("campos") or [])), key=_field_position)
    key, outgoing, entering = None, [], []
    origin_keys = {row["catalogo_id"]: row for row in fields if row["catalogo_id"] != catalog_id and row.get("clave_referencia") is True}

    for row in fields:
        contract = json.loads(row["referencia"]) if row.get("referencia") not in (None, "", "null") else None

        if row["catalogo_id"] == catalog_id and row.get("clave_referencia") is not None:
            key = KeyField(row["campo_id"], row["nombre_campo"], str(row["tipo"]).upper(), row["clave_referencia"] is True, int(row.get("orden") or 0))

        if contract is None:
            continue

        if row["catalogo_id"] == catalog_id:
            if row.get("activo") is True:
                outgoing.append(partial(_ref_field, row, contract, origin_keys.get(contract["catalogo_id"])))
        elif contract.get("catalogo_id") == catalog_id:
            entering.append(partial(_incoming_field, row))

    historic = _is_historic(catalog)

    # La columna de estado solo se consulta si el catalogo escribira con guardas: un fallo de esa lectura no detiene a los no involucrados.
    involved = state.get("proteccion_estado") == PROTECTED or key is not None or bool(outgoing) or bool(entering)
    own_state = [partial(_has_column, catalog, "_activo")] if involved and not historic else []

    # Lecturas independientes entre si (origenes, destinos entrantes y la tabla propia): a la vez (PERF-3), con los resultados y el primer error en el mismo orden que en serie.
    results = parallel.gather(*outgoing, *entering, *own_state)
    refs = results[:len(outgoing)]
    incoming = results[len(outgoing):len(outgoing) + len(entering)]
    has_active = bool(own_state) and results[-1]

    return Plan(catalog, key, refs, incoming, head.get("fp") or "[]", historic, has_active, state)


def _field_position(row: dict) -> tuple:
    return row.get("orden") is None, row.get("orden") or 0, str(row.get("campo_id"))


def _ref_field(row: dict, contract: dict, origin_key: dict | None) -> RefField:
    """Campo REFERENCIA propio con su origen (catalogo activo y columna de estado)."""

    from app.services.catalog_service import catalog_service

    origin_catalog = catalog_service.get_catalog(contract["catalogo_id"])
    valid = origin_key is not None and origin_key["campo_id"] == contract["campo_llave_id"]

    return RefField(row["campo_id"], row["nombre_campo"], str(row["tipo"]).upper(), Origin(
        contract["catalogo_id"],
        compose_table_ref(origin_catalog["proyecto_bigquery"], origin_catalog["dataset_bigquery"], origin_catalog["tabla_bigquery"]),
        origin_key["campo_id"] if valid else None,
        quote_column(origin_key["nombre_campo"]) if valid else None,
        str(origin_key["tipo"]).upper() if valid else None,
        _is_historic(origin_catalog),
        False if _is_historic(origin_catalog) else _has_column(origin_catalog, "_activo"),
    ), int(row.get("orden") or 0))


def _incoming_field(row: dict) -> Incoming:
    """Referencia ENTRANTE. En CUALQUIER estado: un destino desactivado conserva sus datos y puede reactivarse, asi que sus referencias siguen contando y no bloquea las demas escrituras del origen."""

    from app.services.catalog_service import catalog_service

    destination = catalog_service.get_catalog_row_any_status(row["catalogo_id"])

    return Incoming(
        row["catalogo_id"], row["campo_id"],
        compose_table_ref(destination["proyecto_bigquery"], destination["dataset_bigquery"], destination["tabla_bigquery"]),
        quote_column(row["nombre_campo"]), str(row["tipo"]).upper(), destination, row["nombre_campo"], row.get("activo") is True,
    )


def involved_plan(catalog: dict) -> Plan | None:
    """Plan para una escritura de REGISTROS (altas, ediciones, imagenes, importacion, historicos). Un catalogo que ya no admite escrituras segun la lectura fresca responde 404."""

    return _writable(plan_for(catalog))


def _writable(plan: Plan | None) -> Plan | None:
    if plan is None or not plan.involved:
        return None

    if plan.state and (plan.state.get("activo") is not True or plan.state.get("borrado_estado")):
        raise HTTPException(status_code=404, detail="Catalogo no encontrado")

    return plan


def delete_plan(catalog: dict) -> Plan | None:
    """Plan de un borrado FISICO. Con llave declarada o con «conservar bajas» no existe borrado fisico ordinario (P4)."""

    plan = plan_for(catalog)

    if plan is not None and (plan.retains or (plan.key is not None and plan.key.declared)):
        raise rk.ReferenceKeyRejection(rk.REFERENCE_DELETE_FORBIDDEN)

    return _writable(plan)


def assert_record_active(catalog: dict, registro_id: str) -> None:
    """Comprobacion PREVIA a un efecto externo (p. ej. sobrescribir un archivo de imagen). La garantia real esta dentro de la transaccion."""

    plan = involved_plan(catalog)

    if plan is None or not plan.guards_inactive:
        return

    found = list(bigquery_service.client.query(
        f"SELECT COUNT(*) AS n FROM `{plan.table}` t WHERE t.registro_id = @ref_registro AND t.`_activo` = FALSE",
        job_config=build_job_config(OP_REFERENCE_KEY, query_parameters=[_p("ref_registro", registro_id)], catalog_id=plan.catalog_id),
    ).result())

    if found and int(found[0]["n"] or 0) > 0:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_RECORD_INACTIVE)


# --- baja y reactivacion de registros NORMALES (solo guardas: rutas, columnas, filtros e interfaz son de Gestion de registros) ----------

REACTIVATION_ROLES = frozenset({"ADMIN", "SUPER_ADMIN"})


def assert_reactivation_allowed(user: dict, organization_id: str) -> None:
    """Reactivar es exclusivo de ADMIN y SUPER_ADMIN segun el rol EFECTIVO resuelto por el backend (no basta WRITE_RECORDS)."""

    from app.utils.authorization import role_for

    if role_for(user, organization_id) not in REACTIVATION_ROLES:
        raise HTTPException(status_code=403, detail="Solo un administrador puede reactivar registros")


def _status_plan(catalog: dict) -> Plan:
    """Baja y reactivacion exigen un Normal protegido, con «conservar bajas» y su columna fisica: en cualquier otro caso no se escribe."""

    plan = involved_plan(catalog)

    if plan is None or not plan.protected:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_PROTECTION_REQUIRED)

    if not plan.retains or not plan.has_active_column:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_REQUIRES_RETENTION)

    return plan


def record_deactivation_script(catalog: dict, registro_id: str) -> Script:
    """Baja de un registro: controles -> configuracion -> su llave no esta en uso (409 REFERENCE_IN_USE) -> UPDATE de un registro ACTIVO (0 filas = no encontrado).
    La llave no se libera: la reserva permanece."""

    plan = _status_plan(catalog)
    script = _new_script("deactivate_record", plan, target=plan.table)
    script.param("registro_id", registro_id)

    if plan.key is not None and plan.incoming:
        origin = plan.as_origin()
        script.add(f"SET ref_old = (SELECT ANY_VALUE({origin.key('t')}) FROM `{origin.table}` t WHERE t.registro_id = @registro_id);", kind="read_old",
                   column=origin.key_column, entity="registro_id")
        _incoming_checks(script, plan, "ref_old IS NOT NULL", "close_in_use")

    script.add(
        f"UPDATE `{plan.table}` SET `_activo` = FALSE, `_fecha_baja` = CURRENT_DATE('America/Hermosillo'), `fecha_actualizacion` = CURRENT_TIMESTAMP(), `actualizado_por` = @actualizado_por "
        "WHERE registro_id = @registro_id AND COALESCE(`_activo`, TRUE);",
        kind="write", write="set_status", active=False, table=plan.table,
    )
    _row_count(script, 1, rk.REFERENCE_RECORD_NOT_FOUND)

    return script


def record_reactivation_script(catalog: dict, registro_id: str) -> Script:
    """Reactivacion: controles (propio y de cada origen) -> configuracion -> sus referencias SALIENTES existen, son unicas y estan activas -> maximo de activos del origen -> UPDATE
    de un registro INACTIVO. El permiso (`assert_reactivation_allowed`) lo comprueba quien la invoque ANTES."""

    plan = _status_plan(catalog)
    script = _new_script("reactivate_record", plan, target=plan.table)
    script.param("registro_id", registro_id)

    for ref in plan.refs:
        origin = ref.origin
        value = rk.sql_reservation_key(f"d.{quote_column(ref.nombre_campo)}", ref.tipo)
        script.add(f"SET ref_old = (SELECT ANY_VALUE({value}) FROM `{plan.table}` d WHERE d.registro_id = @registro_id);", kind="read_old",
                   column=quote_column(ref.nombre_campo), entity="registro_id", tipo=ref.tipo)

        if origin.key_campo_id is None:
            script.add(f"IF ref_old IS NOT NULL THEN {_raise(rk.REFERENCE_KEY_NOT_DECLARED)} END IF;", kind="old_not_declared")
            continue

        script.add(
            f"IF ref_old IS NOT NULL AND (SELECT COUNT(DISTINCT {origin.entity('o')}) FROM `{origin.table}` o WHERE {origin.key('o')} = ref_old) != 1 "
            f"THEN {_raise(rk.REFERENCE_KEY_NOT_FOUND)} END IF;",
            kind="old_ref_found", origin=origin.catalogo_id,
        )
        script.add(
            f"IF ref_old IS NOT NULL AND NOT EXISTS (SELECT 1 FROM `{origin.table}` o WHERE {origin.key('o')} = ref_old AND {origin.active('o')}) "
            f"THEN {_raise(rk.REFERENCE_KEY_INACTIVE)} END IF;",
            kind="old_ref_active", origin=origin.catalogo_id,
        )

    if plan.key is not None and plan.key.declared:
        origin = plan.as_origin()
        script.add(
            f"IF (SELECT COUNT(DISTINCT {origin.entity('t')}) FROM `{origin.table}` t WHERE {origin.not_closed('t')}) >= {rk.MAX_ORIGIN_ROWS} THEN {_raise(rk.REFERENCE_ORIGIN_TOO_LARGE)} END IF;",
            kind="origin_size", table=origin.table,
        )

    script.add(
        f"UPDATE `{plan.table}` SET `_activo` = TRUE, `_fecha_baja` = NULL, `fecha_actualizacion` = CURRENT_TIMESTAMP(), `actualizado_por` = @actualizado_por "
        "WHERE registro_id = @registro_id AND `_activo` = FALSE;",
        kind="write", write="set_status", active=True, table=plan.table,
    )
    _row_count(script, 1, rk.REFERENCE_RECORD_NOT_FOUND)

    return script


# --- valores de entrada ----------------------------------------------------------------------------------------------------------


def key_value(value, tipo: str):
    """(valor a GUARDAR, forma de comparacion STRING) de una llave. None si no hay valor. Invalida -> 400 REFERENCE_VALUE_INVALID (nunca se sanea en silencio)."""

    tipo = str(tipo).upper()

    if value is None:
        return None, None

    if tipo == "INT64":
        if isinstance(value, str) and re.fullmatch(r"-?\d{1,19}", value.strip()):
            value = int(value.strip())

        if isinstance(value, bool) or not isinstance(value, int):
            raise rk.ReferenceKeyRejection(rk.REFERENCE_VALUE_INVALID)

        return value, str(value)

    try:
        cleaned = rk.clean_string_key(value)
    except ValueError:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_VALUE_INVALID) from None

    if cleaned is None:
        return None, None

    return cleaned, cleaned.upper()


def clean_input(plan: Plan, data: dict, *, creating: bool) -> tuple[dict, dict]:
    """Normaliza los valores de la llave y de los campos REFERENCIA que trae `data`. Devuelve (datos a guardar, {campo_id: forma de comparacion})."""

    cleaned, normalized = dict(data), {}

    fields = ([plan.key] if plan.key is not None else []) + list(plan.refs)

    # El primer valor rechazado es el del primer campo segun el orden configurado, sea la llave o una referencia.
    for item in sorted(fields, key=lambda field_: field_.orden):
        name = item.nombre_campo

        if name in data:
            stored, norm = key_value(data[name], item.tipo)
            cleaned[name] = stored
            normalized[item.campo_id] = norm

        if item is plan.key:
            if item.declared and normalized.get(item.campo_id) is None and (creating or name in data):
                raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_REQUIRED, field=name)
        elif name in data and normalized[item.campo_id] is not None and item.origin.key_campo_id is None:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_KEY_NOT_DECLARED, field=name)

    return cleaned, normalized


# --- construccion de scripts -------------------------------------------------------------------------------------------------


def _p(name: str, value, kind: str = "STRING"):
    return bigquery.ScalarQueryParameter(name, kind, value)


def _raise(code: str) -> str:
    return f"RAISE USING MESSAGE = '{code}';"


@dataclass
class Script:
    """Script transaccional: DECLAREs, BEGIN, pasos (SQL + estructura), COMMIT. Los parametros propios llevan prefijo `ref_`."""

    operation: str
    catalog_id: str
    target: str | None = None
    steps: list[tuple[str, dict]] = field(default_factory=list)
    params: list = field(default_factory=list)

    def add(self, sql: str, **spec) -> None:
        self.steps.append((sql, spec))

    def param(self, name: str, value, kind: str = "STRING") -> str:
        self.params.append(_p(name, value, kind))

        return f"@{name}"

    def array(self, name: str, values: list, kind: str = "STRING") -> str:
        self.params.append(bigquery.ArrayQueryParameter(name, kind, values))

        return f"@{name}"

    def text(self) -> str:
        plan = {"v": 1, "op": self.operation, "catalog": self.catalog_id, "target": self.target, "steps": [spec for _, spec in self.steps]}
        body = "\n".join(sql.strip() for sql, _ in self.steps)

        return (
            f"{PLAN_MARK}{json.dumps(plan, ensure_ascii=True, separators=(',', ':'))}\n"
            "DECLARE ref_n INT64 DEFAULT 0;\nDECLARE ref_old STRING DEFAULT NULL;\n"
            f"BEGIN TRANSACTION;\n{body}\nCOMMIT TRANSACTION;\n"
        )


def _locks(script: Script, controls: list[rc.Control], organization: rc.Control | None = None) -> None:
    ordered = ([organization] if organization else []) + controls

    for control in ordered:
        script.add(rc.lock_step(control), kind="lock", control=control.name)


def _config_check(script: Script, plan: Plan) -> None:
    script.param("ref_catalogo_id", plan.catalog_id)
    script.param("ref_fp", plan.fingerprint)
    script.add(f"IF {fingerprint_sql()} != @ref_fp THEN {_raise(rk.REFERENCE_CONFIG_CHANGED)} END IF;", kind="config")


def _incoming_count(plan: Plan, value_sql: str) -> str:
    """Filas de los destinos que usan el valor (forma de comparacion STRING). Solo un conteo: nunca datos del destino."""

    parts = [f"(SELECT COUNT(*) FROM `{item.table}` d WHERE {rk.sql_reservation_key(f'd.{item.column}', item.tipo)} = {value_sql})" for item in plan.incoming]

    return " + ".join(parts) if parts else "0"


def _incoming_present(item: Incoming) -> bool:
    """La columna del campo existe en la tabla fisica del destino (lectura SIN cache). Un fallo de lectura impide escribir (REFERENCE_STATE_UNAVAILABLE)."""

    return _has_column(item.destination, item.name)


def _incoming_checks(script: Script, plan: Plan, condition: str, kind: str, **spec) -> None:
    """Rechazos por referencias entrantes cuando se cumple `condition` (la llave cambia, se cierra o se da de baja).
    Un destino sin la columna no puede contarse en SQL: si el campo esta ACTIVO se rechaza (REFERENCE_DESTINATION_PENDING), porque la tabla podria actualizarse y recibir valores antes de
    confirmar; si esta INACTIVO nunca tendra la columna ni valores (los nombres no se reutilizan) y no cuenta."""

    ready, pending = [], False

    for item in plan.incoming:
        if _incoming_present(item):
            ready.append(item)
        elif item.active:
            pending = True

    count = _incoming_count(replace(plan, incoming=ready), "ref_old")
    script.add(f"IF {condition} AND ({count}) > 0 THEN {_raise(rk.REFERENCE_IN_USE)} END IF;", kind=kind, **spec)

    if pending:
        script.add(f"IF {condition} THEN {_raise(rk.REFERENCE_DESTINATION_PENDING)} END IF;", kind="destination_pending", **spec)


def _origin_key_checks(script: Script, plan: Plan, registro_param: str, value_param: str, *, creating: bool, entity_sql: str | None = None) -> None:
    """Lado ORIGEN: la llave escrita no pertenece a otra entidad (activa o inactiva) ni esta reservada por otra. En un alta, maximo de registros activos.
    Se lee en UNA sentencia (`ref_n` = primera comprobacion incumplida, NULL si ninguna); los rechazos se evaluan en el mismo orden de siempre."""

    origin = plan.as_origin()
    entity = entity_sql or registro_param
    sized = creating and plan.key.declared
    cases = [
        f"WHEN EXISTS (SELECT 1 FROM `{origin.table}` t WHERE {origin.key('t')} = {value_param} AND {origin.entity('t')} != {entity}) THEN 1",
        f"WHEN EXISTS (SELECT 1 FROM `{_base()}.{RESERVATIONS_TABLE}` r WHERE r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = {value_param} AND r.entidad != {entity}) THEN 2",
    ]

    if sized:
        cases.append(f"WHEN (SELECT COUNT(DISTINCT {origin.entity('t')}) FROM `{origin.table}` t WHERE {origin.not_closed('t')}) >= {rk.MAX_ORIGIN_ROWS} THEN 3")

    script.add(f"SET ref_n = (SELECT CASE {' '.join(cases)} END);", kind="origin_read", table=origin.table, column=origin.key_column, value=value_param[1:],
               entity=entity.lstrip("@"), sized=sized)
    script.add(f"IF ref_n = 1 THEN {_raise(rk.REFERENCE_KEY_NOT_UNIQUE)} END IF;", kind="origin_unique", check=1)
    script.add(f"IF ref_n = 2 THEN {_raise(rk.REFERENCE_KEY_RESERVED)} END IF;", kind="origin_reserved", check=2)

    if sized:
        script.add(f"IF ref_n = 3 THEN {_raise(rk.REFERENCE_ORIGIN_TOO_LARGE)} END IF;", kind="origin_size", check=3)


def _key_change_check(script: Script, plan: Plan, registro_param: str, value_param: str) -> None:
    """Cambiar la llave de un registro referenciado: 409 REFERENCE_IN_USE (la llave anterior se lee dentro de la transaccion)."""

    origin = plan.as_origin()
    script.add(f"SET ref_old = (SELECT ANY_VALUE({origin.key('t')}) FROM `{origin.table}` t WHERE t.registro_id = {registro_param});", kind="read_old", column=origin.key_column,
               entity=registro_param.lstrip("@"))
    _incoming_checks(script, plan, f"ref_old IS NOT NULL AND ref_old != {value_param}", "key_change", value=value_param[1:])


def _reference_checks(script: Script, written: list[tuple[RefField, str]]) -> None:
    """Lado DESTINO: cada valor existe exactamente una vez en su origen y su registro esta activo (CL-04, CL-14).
    TODAS las referencias escritas se leen en UNA sentencia (una sola pasada por origen). `ref_n` es el numero de la primera comprobacion incumplida (NULL si ninguna): tres numeros por
    referencia, en el orden de los campos, asi que gana el mismo rechazo que cuando cada comprobacion era su propia consulta."""

    branches, items = [], []

    for position, (ref, value_param) in enumerate(written):
        origin = ref.origin
        first = 3 * position + 1
        branches.append(
            f"SELECT CASE WHEN x.n = 0 THEN {first} WHEN x.n > 1 THEN {first + 1} WHEN x.vigentes = 0 THEN {first + 2} END AS c FROM ("
            f"SELECT COUNT(DISTINCT {origin.entity('o')}) AS n, COUNTIF({origin.active('o')}) AS vigentes FROM `{origin.table}` o WHERE {origin.key('o')} = {value_param}) x"
        )
        items.append({"origin": origin.catalogo_id, "table": origin.table, "column": origin.key_column, "value": value_param[1:], "first": first})

    union = "\nUNION ALL\n".join(branches)
    script.add(f"SET ref_n = (SELECT MIN(c) FROM (\n{union}\n));", kind="ref_read", items=items)

    for item in items:
        for offset, (kind, code) in enumerate((("ref_found", rk.REFERENCE_KEY_NOT_FOUND), ("ref_unique", rk.REFERENCE_KEY_CONFLICT), ("ref_active", rk.REFERENCE_KEY_INACTIVE))):
            script.add(f"IF ref_n = {item['first'] + offset} THEN {_raise(code)} END IF;", kind=kind, check=item["first"] + offset)


def _row_count(script: Script, expected: int, code: str) -> None:
    script.add(f"IF @@row_count != {expected} THEN {_raise(code)} END IF;", kind="row_count", expected=expected, code=code)


def _reserve(script: Script, plan: Plan, value_param: str, entity_param: str) -> None:
    script.add(
        f"INSERT INTO `{_base()}.{RESERVATIONS_TABLE}` (catalogo_id, campo_id, llave_normalizada, entidad, reservada_en) "
        f"SELECT @ref_catalogo_id, @ref_key_campo, {value_param}, {entity_param}, CURRENT_TIMESTAMP() FROM UNNEST([1]) "
        f"WHERE NOT EXISTS (SELECT 1 FROM `{_base()}.{RESERVATIONS_TABLE}` r WHERE r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = {value_param} AND r.entidad = {entity_param});",
        kind="reserve", value=value_param[1:], entity=entity_param.lstrip("@"),
    )


def _new_script(operation: str, plan: Plan, target: str | None = None) -> Script:
    script = Script(operation, plan.catalog_id, target)
    _locks(script, plan.controls())
    _config_check(script, plan)

    if plan.key is not None:
        script.param("ref_key_campo", plan.key.campo_id)

    return script


def _in_configured_order(plan: Plan, key_checks, ref_checks) -> None:
    """H-ORDEN: emite las comprobaciones segun la posicion configurada (referencias anteriores a la llave, llave, demas referencias), asi que el primer rechazo es el del primer campo.
    Solo cambia el orden: todas siguen dentro de la misma transaccion y antes de escribir."""

    before = [ref for ref in plan.refs if plan.key is not None and ref.orden < plan.key.orden]

    ref_checks(before)
    key_checks()
    ref_checks([ref for ref in plan.refs if ref not in before])


def _destination_checks(script: Script, plan: Plan, normalized: dict, refs: list[RefField]) -> None:
    written = [(ref, script.param(f"ref_v{plan.refs.index(ref)}", normalized[ref.campo_id])) for ref in refs if normalized.get(ref.campo_id) is not None]

    if written:
        _reference_checks(script, written)


def insert_script(plan: Plan, normalized: dict, registro_id_param: str, insert_sql: str) -> Script:
    """Alta NORMAL protegida: controles -> configuracion -> origen (unicidad, reserva, maximo) -> destino (existencia, unicidad, activo) -> INSERT -> 1 fila -> reserva."""

    script = _new_script("insert", plan, target=plan.table)
    key_param = None

    if plan.key is not None and normalized.get(plan.key.campo_id) is not None:
        key_param = script.param("ref_key", normalized[plan.key.campo_id])

    def key_checks() -> None:
        if key_param is not None:
            _origin_key_checks(script, plan, registro_id_param, key_param, creating=True)

    _in_configured_order(plan, key_checks, lambda refs: _destination_checks(script, plan, normalized, refs))
    script.add(insert_sql.strip().rstrip(";") + ";", kind="write", write="insert", table=plan.table)
    _row_count(script, 1, rk.REFERENCE_TARGET_INVALID)

    if key_param is not None and plan.key.declared:
        _reserve(script, plan, key_param, registro_id_param)

    return script


def update_script(plan: Plan, normalized: dict, registro_id_param: str, update_sql: str) -> Script:
    """Edicion NORMAL protegida. Cambiar la llave: unicidad y reserva del valor nuevo, y 409 si la anterior esta referenciada. 0 filas = registro inexistente."""

    script = _new_script("update", plan, target=plan.table)
    key_param = None
    _active_record_check(script, plan, registro_id_param)

    # Historico (correccion en sitio): el motor ya prohibe cambiar la clave de negocio = llave; solo se comprueban las referencias escritas.
    if plan.key is not None and not plan.historic and normalized.get(plan.key.campo_id) is not None:
        key_param = script.param("ref_key", normalized[plan.key.campo_id])

    def key_checks() -> None:
        if key_param is None:
            return

        _origin_key_checks(script, plan, registro_id_param, key_param, creating=False)

        if plan.incoming:
            _key_change_check(script, plan, registro_id_param, key_param)

    _in_configured_order(plan, key_checks, lambda refs: _destination_checks(script, plan, normalized, refs))
    script.add(update_sql.strip().rstrip(";") + ";", kind="write", write="update", table=plan.table)
    _row_count(script, 1, rk.REFERENCE_RECORD_NOT_FOUND)

    if key_param is not None and plan.key.declared:
        _reserve(script, plan, key_param, registro_id_param)

    return script


def _active_record_check(script: Script, plan: Plan, registro_param: str) -> None:
    """Un registro dado de baja no se edita (ni su imagen): solo la reactivacion autorizada lo devuelve."""

    if not plan.guards_inactive:
        return

    script.add(
        f"IF EXISTS (SELECT 1 FROM `{plan.table}` t WHERE t.registro_id = {registro_param} AND t.`_activo` = FALSE) THEN {_raise(rk.REFERENCE_RECORD_INACTIVE)} END IF;",
        kind="record_active", entity=registro_param.lstrip("@"),
    )


def delete_script(plan: Plan, registro_id_param: str, delete_sql: str) -> Script:
    """Borrado fisico de un catalogo involucrado SIN llave declarada (destino, o llave retirada): bajo los controles y con la configuracion comprobada (una declaracion concurrente -> 409)."""

    script = _new_script("delete", plan, target=plan.table)
    script.add(delete_sql.strip().rstrip(";") + ";", kind="write", write="delete", table=plan.table)
    _row_count(script, 1, rk.REFERENCE_RECORD_NOT_FOUND)

    return script


# --- ejecucion -----------------------------------------------------------------------------------------------------------------


def labels_for(config) -> None:
    config.labels = {**(config.labels or {}), TXN_LABEL: "1"}


def rejection_from_error(error, sql: str = "", catalog_id: str | None = None) -> HTTPException | None:
    """Traduccion de un error de BigQuery de un script protegido: nuestro RAISE -> rechazo estable; aborto por concurrencia -> 409 CATALOG_BUSY; control ausente -> REFERENCE_CONTROL_MISSING."""

    code = rk.code_from_error(error)

    if code is None and rc.is_serialization_abort(error):
        code = rk.CATALOG_BUSY

    if code is None:
        return None

    if code == rk.REFERENCE_CONTROL_MISSING:
        logger.error("Falta una tabla o fila de control de referencias: no se modifico nada")

    return rk.ReferenceKeyRejection(code).about(sql, catalog_id=catalog_id, cause=str(error))


def _with_params(config: bigquery.QueryJobConfig, extra) -> bigquery.QueryJobConfig:
    """Anade parametros SIN releer los que ya estan: la libreria no vuelve a entender un DATETIME escrito con espacio (ni un TIMESTAMP con desfase) y la lectura fallaba antes de enviar nada."""

    resource = config.to_api_repr()
    query = resource.setdefault("query", {})
    query["queryParameters"] = [*query.get("queryParameters", []), *(parameter.to_api_repr() for parameter in extra)]
    query["parameterMode"] = "NAMED"

    return bigquery.QueryJobConfig.from_api_repr(resource)


def execute(script: Script, config_factory, *, sleep=None, retries: int = rc.MAX_RETRIES):
    """Ejecuta un script protegido SIN clave E2: nuestros RAISE -> rechazo (sin reintento); aborto por concurrencia -> hasta 3 reintentos con espera aleatoria, despues 409 CATALOG_BUSY.
    Devuelve el job confirmado."""

    text, attempts = script.text(), 1 + retries

    for attempt in range(1, attempts + 1):
        config = _with_params(config_factory(), script.params)
        labels_for(config)

        try:
            # job_retry=None: la libreria no debe reenviar el script por su cuenta (backendError/internalError son ambiguos); el unico reintento es el de abajo, ante un aborto confirmado.
            job = bigquery_service.client.query(text, job_config=config, job_retry=None)
            job.result()

            return job
        except GoogleAPICallError as error:
            if rk.code_from_error(error) is not None:
                raise rejection_from_error(error, text, script.catalog_id) from error

            if not rc.is_serialization_abort(error):
                raise

            if attempt >= attempts:
                raise rk.ReferenceKeyRejection(rk.CATALOG_BUSY) from error

            (sleep or rc.pause_before_retry)(attempt)


@contextmanager
def record_not_found_as_404():
    """Un registro inexistente en una edicion o baja protegida responde EXACTAMENTE como el camino de siempre (404 "Registro no encontrado")."""

    try:
        yield
    except rk.ReferenceKeyRejection as rejection:
        if rejection.code == rk.REFERENCE_RECORD_NOT_FOUND:
            raise HTTPException(status_code=404, detail="Registro no encontrado") from rejection

        raise


def plan_comment(text: str) -> dict | None:
    """Estructura de un script protegido (primera linea), o None."""

    first = str(text or "").lstrip().split("\n", 1)[0]

    if not first.startswith(PLAN_MARK):
        return None

    try:
        return json.loads(first[len(PLAN_MARK):])
    except ValueError:
        return None


# --- importacion HISTORICA: comprobaciones por lista (la NORMAL protegida usa staging, reference_import) ----------------------------


def _pairs(keys: str, entities: str) -> str:
    """(llave, entidad) de una importacion: dos arreglos paralelos unidos por posicion."""

    return f"(SELECT k, e FROM UNNEST({keys}) AS k WITH OFFSET n JOIN UNNEST({entities}) AS e WITH OFFSET m ON n = m)"


def _origin_pair_columns(plan: Plan, pairs_alias: str) -> tuple[str, str, str]:
    """Expresiones (llave de otra entidad, reservada por otra entidad, cambia la llave actual de la misma entidad) por par."""

    origin = plan.as_origin()
    base = _base()
    entity = origin.entity("t")

    return (
        f"(SELECT COUNT(*) FROM `{origin.table}` t WHERE {origin.key('t')} = {pairs_alias}.k AND {entity} != {pairs_alias}.e)",
        f"(SELECT COUNT(*) FROM `{base}.{RESERVATIONS_TABLE}` r WHERE r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = {pairs_alias}.k AND r.entidad != {pairs_alias}.e)",
        f"(SELECT COUNT(*) FROM `{origin.table}` t WHERE {entity} = {pairs_alias}.e AND {origin.key('t')} IS NOT NULL AND {origin.key('t')} != {pairs_alias}.k)",
    )


def _ref_value_columns(ref: RefField, value: str) -> tuple[str, str]:
    origin = ref.origin

    return (
        f"(SELECT COUNT(DISTINCT {origin.entity('o')}) FROM `{origin.table}` o WHERE {origin.key('o')} = {value})",
        f"(SELECT COUNT(*) FROM `{origin.table}` o WHERE {origin.key('o')} = {value} AND {origin.active('o')})",
    )


def import_problems(plan: Plan, rows: list[dict]) -> list[str]:
    """Comprobacion PREVIA de solo lectura para informar CADA fila (CL-04). La garantia real son las comprobaciones agregadas dentro de la transaccion."""

    # H-ORDEN: un grupo de problemas por campo; se devuelven segun la posicion configurada (a igual posicion, la llave primero).
    groups: list[tuple[int, list[str]]] = []
    problems: list[str] = []
    keyed = [row for row in rows if row.get("key") is not None]

    if plan.key is not None and keyed:
        taken, reserved, changed = _origin_pair_columns(plan, "i")
        found = list(bigquery_service.client.query(
            f"SELECT i.k AS k, i.e AS e, {taken} AS taken, {reserved} AS reserved, {changed} AS changed FROM {_pairs('@ref_keys', '@ref_entities')} i",
            job_config=build_job_config(OP_REFERENCE_KEY, query_parameters=[
                _p("ref_catalogo_id", plan.catalog_id),
                bigquery.ArrayQueryParameter("ref_keys", "STRING", [row["key"] for row in keyed]),
                bigquery.ArrayQueryParameter("ref_entities", "STRING", [row["registro_id"] for row in keyed]),
            ], catalog_id=plan.catalog_id),
        ).result())
        state = {(row["k"], row["e"]): row for row in found}
        groups.append((plan.key.orden, problems))

        for row in keyed:
            hit = state.get((row["key"], row["registro_id"])) or {}

            if int(hit.get("changed") or 0) > 0:
                problems.append(f"Fila {row['row']}: la importación no puede cambiar la llave de un registro existente")
            elif int(hit.get("taken") or 0) > 0:
                problems.append(f"Fila {row['row']}: la llave ya pertenece a otro registro")
            elif int(hit.get("reserved") or 0) > 0:
                problems.append(f"Fila {row['row']}: la llave está reservada por otro registro")

    for ref in plan.refs:
        values = sorted({row["refs"][ref.campo_id] for row in rows if row["refs"].get(ref.campo_id) is not None})

        if not values:
            continue

        problems = []
        groups.append((ref.orden, problems))
        total, active = _ref_value_columns(ref, "v")
        counted = list(bigquery_service.client.query(
            f"SELECT v, {total} AS n, {active} AS active FROM UNNEST(@ref_values) AS v",
            job_config=build_job_config(OP_REFERENCE_KEY, query_parameters=[bigquery.ArrayQueryParameter("ref_values", "STRING", values)], catalog_id=plan.catalog_id),
        ).result())
        state = {row["v"]: row for row in counted}

        for row in rows:
            value = row["refs"].get(ref.campo_id)

            if value is None:
                continue

            hit = state.get(value) or {}
            n, live = int(hit.get("n") or 0), int(hit.get("active") or 0)

            if n == 0:
                problems.append(f"Fila {row['row']}: {ref.nombre_campo} no existe en el catálogo de origen")
            elif n > 1:
                problems.append(f"Fila {row['row']}: {ref.nombre_campo} está repetida en el catálogo de origen")
            elif live == 0:
                problems.append(f"Fila {row['row']}: {ref.nombre_campo} corresponde a un registro inactivo")

    return [message for _, group in sorted(groups, key=lambda item: item[0]) for message in group]


def _import_origin_checks(script: Script, plan: Plan, keyed: list[dict], adding: int) -> None:
    keys = script.array("ref_keys", [row["key"] for row in keyed])
    entities = script.array("ref_entities", [row["registro_id"] for row in keyed])
    taken, reserved, changed = _origin_pair_columns(plan, "i")
    pairs = _pairs(keys, entities)
    script.add(f"IF EXISTS (SELECT 1 FROM {pairs} i WHERE {changed} > 0) THEN {_raise(rk.REFERENCE_KEY_CHANGE_FORBIDDEN)} END IF;", kind="import_key_change")
    script.add(f"IF EXISTS (SELECT 1 FROM {pairs} i WHERE {taken} > 0) THEN {_raise(rk.REFERENCE_KEY_NOT_UNIQUE)} END IF;", kind="import_unique")
    script.add(f"IF EXISTS (SELECT 1 FROM {pairs} i WHERE {reserved} > 0) THEN {_raise(rk.REFERENCE_KEY_RESERVED)} END IF;", kind="import_reserved")

    if adding and plan.key.declared:
        origin = plan.as_origin()
        script.add(
            f"IF (SELECT COUNT(DISTINCT {origin.entity('t')}) FROM `{origin.table}` t WHERE {origin.not_closed('t')}) + {adding} > {rk.MAX_ORIGIN_ROWS} "
            f"THEN {_raise(rk.REFERENCE_ORIGIN_TOO_LARGE)} END IF;",
            kind="origin_size", adding=adding,
        )


def _import_reference_checks(script: Script, plan: Plan, rows: list[dict], refs: list[RefField]) -> None:
    for ref in refs:
        index = plan.refs.index(ref)
        values = sorted({row["refs"][ref.campo_id] for row in rows if row["refs"].get(ref.campo_id) is not None})

        if not values:
            continue

        array = script.array(f"ref_vals{index}", values)
        total, active = _ref_value_columns(ref, "v")
        spec = {"origin": ref.origin.catalogo_id, "values": array[1:]}
        script.add(f"IF EXISTS (SELECT 1 FROM UNNEST({array}) v WHERE {total} = 0) THEN {_raise(rk.REFERENCE_KEY_NOT_FOUND)} END IF;", kind="import_ref_found", **spec)
        script.add(f"IF EXISTS (SELECT 1 FROM UNNEST({array}) v WHERE {total} > 1) THEN {_raise(rk.REFERENCE_KEY_CONFLICT)} END IF;", kind="import_ref_unique", **spec)
        script.add(f"IF EXISTS (SELECT 1 FROM UNNEST({array}) v WHERE {active} = 0) THEN {_raise(rk.REFERENCE_KEY_INACTIVE)} END IF;", kind="import_ref_active", **spec)


def _import_reserve(script: Script, entities_param: str = "@ref_entities") -> None:
    script.add(
        f"INSERT INTO `{_base()}.{RESERVATIONS_TABLE}` (catalogo_id, campo_id, llave_normalizada, entidad, reservada_en) "
        f"SELECT @ref_catalogo_id, @ref_key_campo, i.k, i.e, CURRENT_TIMESTAMP() FROM {_pairs('@ref_keys', entities_param)} i "
        f"WHERE NOT EXISTS (SELECT 1 FROM `{_base()}.{RESERVATIONS_TABLE}` r WHERE r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = i.k AND r.entidad = i.e);",
        kind="import_reserve",
    )


# --- historicos ---------------------------------------------------------------------------------------------------------------
# En un Historico la llave declarada ES la clave de negocio (regla de etapa 1) y el motor ya prohibe cambiarla (cambio, reingreso y correccion). La entidad de una reserva es, como en
# la etapa 1, la propia clave guardada (`CAST(clave AS STRING)`); el conteo de entidades del destino usa `_entidad_id`.

CLOSE_CONFLICT_MARK = "cm_temporal_close_conflict"


@dataclass
class RawScript:
    """Script ya compuesto (motor historico aumentado) con sus parametros de referencia."""

    sql: str
    params: list
    catalog_id: str

    def text(self) -> str:
        return self.sql


def historic_entity(stored) -> str:
    return str(stored)


def guard_historic(plan: Plan, sql: str, *, new_key: tuple[str, str] | None = None, refs: dict | None = None, closing_param: str | None = None,
                   import_pairs: list[tuple[str, str]] | None = None, import_rows: list[dict] | None = None) -> RawScript:
    """Inserta en un script del motor historico (`DECLARE ...; BEGIN TRANSACTION; ...; COMMIT TRANSACTION;`), justo despues de BEGIN, los controles, la huella de configuracion y las
    comprobaciones; y antes del COMMIT, las reservas. El motor conserva sus invariantes (ASSERT); aqui solo se agrega la integridad de referencias.
      new_key       (forma de comparacion, entidad) de un alta.
      refs          {campo_id: forma de comparacion} de los campos REFERENCIA escritos.
      closing_param parametro con el `_entidad_id` que se cierra: 409 REFERENCE_IN_USE si su llave esta referenciada.
      import_pairs  [(forma de comparacion, entidad)] de una importacion; import_rows [{row, refs}] para sus referencias."""

    if "BEGIN TRANSACTION;" not in sql or "COMMIT TRANSACTION;" not in sql:
        raise ValueError("El script historico no es una transaccion")

    script = _new_script("historic", plan, target=plan.table)
    origin = plan.as_origin() if plan.key is not None else None

    def key_checks() -> None:
        if origin is not None and new_key is not None:
            key_param = script.param("ref_key", new_key[0])
            entity_param = script.param("ref_key_entity", new_key[1])
            script.add(f"IF EXISTS (SELECT 1 FROM `{origin.table}` t WHERE {origin.key('t')} = {key_param}) THEN {_raise(rk.REFERENCE_KEY_NOT_UNIQUE)} END IF;",
                       kind="origin_unique", table=origin.table, column=origin.key_column, value="ref_key", entity=None)
            script.add(
                f"IF EXISTS (SELECT 1 FROM `{_base()}.{RESERVATIONS_TABLE}` r WHERE r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = {key_param} AND r.entidad != {entity_param}) "
                f"THEN {_raise(rk.REFERENCE_KEY_RESERVED)} END IF;",
                kind="origin_reserved", value="ref_key", entity="ref_key_entity",
            )

            if plan.key.declared:
                script.add(f"IF (SELECT COUNT(DISTINCT {origin.entity('t')}) FROM `{origin.table}` t WHERE {origin.not_closed('t')}) >= {rk.MAX_ORIGIN_ROWS} THEN {_raise(rk.REFERENCE_ORIGIN_TOO_LARGE)} END IF;",
                           kind="origin_size", table=origin.table)

        if origin is not None and import_pairs:
            keys = script.array("ref_keys", [key for key, _ in import_pairs])
            script.array("ref_entities", [entity for _, entity in import_pairs])
            script.add(f"IF EXISTS (SELECT 1 FROM UNNEST({keys}) k JOIN `{origin.table}` t ON {origin.key('t')} = k) THEN {_raise(rk.REFERENCE_KEY_NOT_UNIQUE)} END IF;",
                       kind="import_unique_new", table=origin.table, column=origin.key_column)
            script.add(
                f"IF EXISTS (SELECT 1 FROM {_pairs('@ref_keys', '@ref_entities')} i JOIN `{_base()}.{RESERVATIONS_TABLE}` r ON r.catalogo_id = @ref_catalogo_id AND r.llave_normalizada = i.k "
                f"AND r.entidad != i.e) THEN {_raise(rk.REFERENCE_KEY_RESERVED)} END IF;",
                kind="import_reserved",
            )

            if plan.key.declared:
                script.add(
                    f"IF (SELECT COUNT(DISTINCT {origin.entity('t')}) FROM `{origin.table}` t WHERE {origin.not_closed('t')}) + {len(import_pairs)} > {rk.MAX_ORIGIN_ROWS} "
                    f"THEN {_raise(rk.REFERENCE_ORIGIN_TOO_LARGE)} END IF;",
                    kind="origin_size", adding=len(import_pairs),
                )

        if origin is not None and closing_param is not None and plan.incoming:
            script.add(f"SET ref_old = (SELECT ANY_VALUE({origin.key('t')}) FROM `{origin.table}` t WHERE t.`_entidad_id` = {closing_param});", kind="read_old_entity", entity=closing_param.lstrip("@"))
            _incoming_checks(script, plan, "ref_old IS NOT NULL", "close_in_use")

    def ref_checks(subset: list[RefField]) -> None:
        _destination_checks(script, plan, refs or {}, subset)

        if import_rows:
            _import_reference_checks(script, plan, import_rows, subset)

    _in_configured_order(plan, key_checks, ref_checks)

    prefix_steps = list(script.steps)

    if origin is not None and plan.key.declared and new_key is not None:
        _reserve(script, plan, "@ref_key", "@ref_key_entity")

    if origin is not None and plan.key.declared and import_pairs:
        _import_reserve(script)

    suffix_steps = script.steps[len(prefix_steps):]
    header = f"{PLAN_MARK}{json.dumps({'v': 1, 'op': 'historic', 'catalog': plan.catalog_id, 'target': plan.table, 'steps': [spec for _, spec in prefix_steps] + [{'kind': 'engine'}] + [spec for _, spec in suffix_steps]}, ensure_ascii=True, separators=(',', ':'))}\n"
    declares = "DECLARE ref_n INT64 DEFAULT 0;\nDECLARE ref_old STRING DEFAULT NULL;\n"
    prefix = "\n".join(step.strip() for step, _ in prefix_steps)
    suffix = "\n".join(step.strip() for step, _ in suffix_steps)
    body = sql.replace("BEGIN TRANSACTION;", f"BEGIN TRANSACTION;\n{prefix}", 1)
    head, tail = body.rsplit("COMMIT TRANSACTION;", 1)

    return RawScript(header + declares + head + (suffix + "\n" if suffix else "") + "COMMIT TRANSACTION;" + tail, list(script.params), plan.catalog_id)


def historic_close_sql(close_sql: str) -> str:
    """El cierre de vigencia es UNA sentencia; con controles se envuelve en una transaccion. 0 filas = conflicto de version del motor (marca propia, no de referencias)."""

    return f"DECLARE n INT64;\nBEGIN TRANSACTION;\n{close_sql.strip().rstrip(';')};\nIF @@row_count != 1 THEN RAISE USING MESSAGE = '{CLOSE_CONFLICT_MARK}'; END IF;\nCOMMIT TRANSACTION;"


# --- estructura: campos y catalogos ------------------------------------------------------------------------------------------


def _referencing_fields_sql(base: str, field_param: str) -> str:
    """Campos REFERENCIA (activos o no) de cualquier catalogo que usan `field_param` como llave o presentacion del catalogo `@ref_catalogo_id`."""

    return (
        f"SELECT 1 FROM `{base}.catalogos_campos` r WHERE r.referencia IS NOT NULL AND JSON_VALUE(r.referencia, '$.catalogo_id') = @ref_catalogo_id "
        f"AND (JSON_VALUE(r.referencia, '$.campo_llave_id') = {field_param} OR JSON_VALUE(r.referencia, '$.campo_presentacion_id') = {field_param})"
    )


def field_change_guard(catalog: dict, campo_id: str, *, type_change: bool) -> tuple[str, list] | None:
    """Desactivar o cambiar el tipo de un campo. Devuelve (pasos SQL para el inicio de la transaccion, parametros) si el catalogo esta PROTEGIDO o es ORIGEN (llave declarada o reservada):
    con su control tomado se comprueba que el campo no es la llave (REFERENCE_KEY_RESERVED) ni la llave/presentacion de ninguna referencia (REFERENCE_IN_USE).
    Cambiar el tipo de un campo REFERENCIA se rechaza siempre (REFERENCE_FIELD_IMMUTABLE). None = sin guarda (catalogo no involucrado o metadata sin migrar)."""

    plan = plan_for(catalog)

    if plan is None:
        return None

    if type_change and any(ref.campo_id == campo_id for ref in plan.refs):
        raise rk.ReferenceKeyRejection(rk.REFERENCE_FIELD_IMMUTABLE)

    if plan.key is None and not plan.protected:
        return None

    base = _base()
    control = rc.control_for(rc.SCOPE_CATALOG, plan.catalog_id)
    steps = [
        rc.lock_step(control).strip(),
        f"IF {fingerprint_sql(base)} != @ref_fp THEN {_raise(rk.REFERENCE_CONFIG_CHANGED)} END IF;",
        f"IF EXISTS (SELECT 1 FROM `{base}.catalogos_campos` k WHERE k.catalogo_id = @ref_catalogo_id AND k.campo_id = @ref_campo_id AND k.clave_referencia IS NOT NULL) "
        f"THEN {_raise(rk.REFERENCE_KEY_RESERVED)} END IF;",
        f"IF EXISTS ({_referencing_fields_sql(base, '@ref_campo_id')}) THEN {_raise(rk.REFERENCE_IN_USE)} END IF;",
    ]
    params = [_p("ref_catalogo_id", plan.catalog_id), _p("ref_fp", plan.fingerprint), _p("ref_campo_id", campo_id)]

    return "\n".join(steps), params


def catalog_state_guard(catalog: dict, update_sql: str, *, organization_id: str | None, all_incoming: bool = False) -> Script | None:
    """Desactivar un catalogo o marcarlo para eliminacion definitiva (P5, CL-06). Si el catalogo es origen o destino de referencias, la escritura va en una transaccion:
    control de la organizacion -> control del catalogo -> huella -> referencias entrantes ACTIVAS (409 REFERENCE_IN_USE, solo conteo) -> UPDATE (1 fila).
    None = sin guarda."""

    plan = plan_for(catalog)

    if plan is None or not plan.involved:
        return None

    base = _base()
    script = Script("catalog_state", plan.catalog_id, target=f"{base}.catalogos")

    if organization_id:
        organization = rc.control_for(rc.SCOPE_ORGANIZATION, organization_id)
        script.add(rc.lock_step(organization), kind="lock", control=organization.name)

    own = rc.control_for(rc.SCOPE_CATALOG, plan.catalog_id)
    script.add(rc.lock_step(own), kind="lock", control=own.name)
    _config_check(script, plan)
    script.add(
        f"IF (SELECT COUNT(*) FROM `{base}.catalogos_campos` f WHERE f.referencia IS NOT NULL{'' if all_incoming else ' AND f.activo = TRUE'} AND f.catalogo_id != @ref_catalogo_id "
        f"AND JSON_VALUE(f.referencia, '$.catalogo_id') = @ref_catalogo_id) > 0 THEN {_raise(rk.REFERENCE_IN_USE)} END IF;",
        kind="incoming_active", all=all_incoming,
    )
    script.add(update_sql.strip().rstrip(";") + ";", kind="write", write="catalog_state")
    _row_count(script, 1, rk.REFERENCE_TARGET_INVALID)

    return script


def run_catalog_state(script: Script, query_parameters: list, organization_id: str | None) -> None:
    """Ejecuta la transaccion de estado del catalogo (reintento acotado ante abortos, rechazos estables)."""

    execute(script, lambda: build_job_config(OP_REFERENCE_KEY, query_parameters=list(query_parameters), kind="dml", organization_id=organization_id, catalog_id=script.catalog_id))


def unprotect_script(catalog_id: str, organization_id: str, inactive_table: str | None) -> Script:
    """Salida del modo protegido (opcion B). Controles de organizacion y catalogo (los mismos que toman declaracion, campos REFERENCIA y toda escritura protegida: quedan serializadas)
    -> el catalogo sigue activo, sin eliminacion y PROTEGIDO -> sin llave DECLARADA, sin referencias salientes ni entrantes (activas o no) y sin registros dados de baja -> NULL.
    No toca reservas ni controles. Una escritura planificada antes encuentra otra huella (el estado forma parte) y no confirma."""

    base = _base()
    script = Script("unprotect", catalog_id, target=f"{base}.catalogos")

    for control in (rc.control_for(rc.SCOPE_ORGANIZATION, organization_id), rc.control_for(rc.SCOPE_CATALOG, catalog_id)):
        script.add(rc.lock_step(control), kind="lock", control=control.name)

    script.param("ref_catalogo_id", catalog_id)
    script.add(
        f"IF NOT EXISTS (SELECT 1 FROM `{base}.catalogos` c WHERE c.catalogo_id = @ref_catalogo_id AND c.activo = TRUE AND COALESCE(c.borrado_solicitado, FALSE) = FALSE "
        f"AND c.borrado_estado IS NULL AND c.proteccion_estado = '{PROTECTED}') THEN {_raise(rk.REFERENCE_TARGET_INVALID)} END IF;",
        kind="unprotect_state",
    )
    script.add(
        f"IF EXISTS (SELECT 1 FROM `{base}.catalogos_campos` f WHERE (f.catalogo_id = @ref_catalogo_id AND (f.clave_referencia = TRUE OR f.referencia IS NOT NULL)) "
        f"OR (f.referencia IS NOT NULL AND JSON_VALUE(f.referencia, '$.catalogo_id') = @ref_catalogo_id)) THEN {_raise(rk.REFERENCE_UNPROTECT_BLOCKED)} END IF;",
        kind="unprotect_references",
    )

    if inactive_table is not None:
        script.add(f"IF EXISTS (SELECT 1 FROM `{inactive_table}` t WHERE t.`_activo` = FALSE) THEN {_raise(rk.REFERENCE_UNPROTECT_BLOCKED)} END IF;",
                   kind="unprotect_inactive", table=inactive_table)

    script.add(
        f"UPDATE `{base}.catalogos` SET proteccion_estado = NULL, fecha_actualizacion = CURRENT_TIMESTAMP() WHERE catalogo_id = @ref_catalogo_id AND proteccion_estado = '{PROTECTED}';",
        kind="unprotect_write",
    )
    _row_count(script, 1, rk.REFERENCE_TARGET_INVALID)

    return script


def vigencia_guard(catalog: dict) -> tuple[str, list] | None:
    """Configurar la vigencia (clave de negocio y versionados) de un Historico protegido o con llave: control -> configuracion -> sin llave declarada ni reservada
    (la llave ES la clave de negocio). Devuelve (pasos al inicio de la transaccion, parametros), o None."""

    plan = plan_for(catalog)

    if plan is None or not (plan.protected or plan.key is not None):
        return None

    base = _base()
    steps = [
        rc.lock_step(rc.control_for(rc.SCOPE_CATALOG, plan.catalog_id)).strip(),
        f"IF {fingerprint_sql(base)} != @ref_fp THEN {_raise(rk.REFERENCE_CONFIG_CHANGED)} END IF;",
        f"IF EXISTS (SELECT 1 FROM `{base}.catalogos_campos` k WHERE k.catalogo_id = @ref_catalogo_id AND k.clave_referencia IS NOT NULL) "
        f"THEN {_raise(rk.REFERENCE_KEY_RESERVED)} END IF;",
    ]

    return "\n".join(steps), [_p("ref_catalogo_id", plan.catalog_id), _p("ref_fp", plan.fingerprint)]


def born_protected_controls(organization_id: str, catalog_id: str) -> None:
    """Un catalogo que NACE protegido tiene sus controles ANTES de que exista su fila: nadie puede haber planificado una escritura sin ellos."""

    for scope, identifier in ((rc.SCOPE_ORGANIZATION, organization_id), (rc.SCOPE_CATALOG, catalog_id)):
        rc.ensure(rc.control_for(scope, identifier), organization_id=organization_id, catalog_id=catalog_id)


# --- campos REFERENCIA (contrato backend minimo de etapa 2; sin interfaz) -------------------------------------------------------

MAX_CYCLE_DEPTH = 64


def _field_invalid(reason: str) -> rk.ReferenceKeyRejection:
    return rk.ReferenceKeyRejection(rk.REFERENCE_FIELD_INVALID, reason=reason)


def _dataset_allowed(destination: dict, origin: dict, entries=None) -> bool:
    """El dataset del origen esta en la allowlist de la organizacion (o, en la transicion sin filas, es la configuracion de la organizacion = el del destino).
    `entries`: allowlist ya leida (todas las filas de la organizacion) para no repetir la consulta por origen; sin ella se lee aqui."""

    from app.services.catalog_dataset_service import catalog_dataset_service

    entries = [entry for entry in (catalog_dataset_service.load_allowlist(destination["organizacion_id"]) if entries is None else entries) if entry.activo]

    if not entries:
        return (origin.get("proyecto_bigquery"), origin.get("dataset_bigquery")) == (destination.get("proyecto_bigquery"), destination.get("dataset_bigquery"))

    return any((entry.proyecto_bigquery, entry.dataset_bigquery) == (origin.get("proyecto_bigquery"), origin.get("dataset_bigquery")) for entry in entries)


def _dataset_location(catalog: dict) -> str:
    """Region del dataset del catalogo (se cachea con la metadata). No poder leerla impide decidir: no se continua."""

    from app.utils.cache import metadata_cache

    reference = f"{catalog['proyecto_bigquery']}.{catalog['dataset_bigquery']}"
    key = ("reference_dataset_location", reference)
    hit, value = metadata_cache.get(key)

    if hit:
        return value

    try:
        value = str(bigquery_service.client.get_dataset(reference).location or "").strip().upper()
    except Exception as error:  # noqa: BLE001
        logger.error("reference_dataset_location_unavailable error=%s", type(error).__name__)          # sin ids ni nombres
        raise rk.ReferenceKeyRejection(rk.REFERENCE_STATE_UNAVAILABLE) from error

    if not value:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_STATE_UNAVAILABLE)

    metadata_cache.set(key, value)

    return value


def same_region(destination: dict, origin: dict) -> bool:
    """El mismo dataset esta por definicion en la misma region: no se consulta nada."""

    if (destination.get("proyecto_bigquery"), destination.get("dataset_bigquery")) == (origin.get("proyecto_bigquery"), origin.get("dataset_bigquery")):
        return True

    return _dataset_location(destination) == _dataset_location(origin)


def prepare_reference_field(destination: dict, raw_contract, tipo, *, calculated: bool) -> tuple[dict, dict, str]:
    """Valida un campo REFERENCIA nuevo ANTES de escribir (CL-03). Devuelve (contrato canonico, catalogo origen, tipo del campo = tipo de la llave).
    Rechaza: interruptor apagado, contrato invalido, campo calculado, mismo catalogo, otra organizacion, otro proyecto, dataset fuera de la allowlist, origen inactivo o en eliminacion,
    llave no declarada o distinta, tipo distinto, presentacion inexistente/inactiva/calculada/IMAGEN. La transaccion vuelve a comprobar lo que puede cambiar."""

    from app.services.catalog_service import CalculatedFieldsDisabledError, calculated_fields_enabled
    from app.services.reference_key_service import reference_key_service, require_enabled

    require_enabled()

    if calculated:
        raise _field_invalid("calculated")

    contract = rk.validate_contract(raw_contract)

    if contract["catalogo_id"].lower() == str(destination["catalogo_id"]).lower():
        raise _field_invalid("same_catalog")

    # El origen se lee con los lectores FRESCOS del servicio de llave: los generales del catalogo no piden las columnas de eliminacion ni `clave_referencia` (R15) y no pueden pedirlas,
    # porque deben seguir funcionando con la metadata sin migrar.
    try:
        origin = reference_key_service._catalog_state(contract["catalogo_id"])
    except HTTPException:
        raise _field_invalid("origin_not_found") from None

    if origin.get("organizacion_id") != destination.get("organizacion_id"):
        raise _field_invalid("origin_not_found")           # otra organizacion: no se revela que exista

    if origin.get("proyecto_bigquery") != destination.get("proyecto_bigquery"):
        raise _field_invalid("other_project")

    if not _dataset_allowed(destination, origin):
        raise _field_invalid("dataset_not_allowed")

    if not same_region(destination, origin):
        raise _field_invalid("other_region")

    if origin.get("activo") is not True or origin.get("borrado_solicitado") or origin.get("borrado_estado"):
        raise _field_invalid("origin_inactive")

    fields = {field["campo_id"]: field for field in reference_key_service._fields(origin["catalogo_id"]) if field.get("activo") is True}

    if not calculated_fields_enabled() and any(field.get("calculo") for field in fields.values()):
        raise CalculatedFieldsDisabledError()       # como en la lectura general: no se opera sobre un catalogo con calculados con la funcion apagada

    key = fields.get(contract["campo_llave_id"])
    shown = fields.get(contract["campo_presentacion_id"])

    if key is None or key.get("clave_referencia") is not True:
        raise _field_invalid("key_not_declared")

    key_type = str(key["tipo"]).upper()

    if tipo not in (None, "") and str(tipo).upper() != key_type:
        raise _field_invalid("type_mismatch")

    if shown is None or shown.get("activo") is False or shown.get("calculado") or shown.get("calculo") or str(shown.get("tipo", "")).upper() == "IMAGEN":
        raise _field_invalid("presentation_invalid")

    if _presentation_pending(origin, key["nombre_campo"], shown["nombre_campo"]):
        raise _field_invalid("presentation_pending")       # sin la columna fisica la vista `__ref` del destino no podria construirse

    return contract, origin, key_type


def _name_used_sql(base: str) -> str:
    """Campos del catalogo (ACTIVOS O NO) que ya usaron el nombre."""

    return f"SELECT 1 FROM `{base}.catalogos_campos` n WHERE n.catalogo_id = @catalogo_id AND UPPER(n.nombre_campo) = UPPER(@nombre_campo)"


def assert_name_never_used(catalog_id: str, name: str) -> None:
    """V1: un campo REFERENCIA solo usa un nombre (y columna) nunca utilizado; asi ninguna escritura planificada antes puede nombrar su columna. La transaccion lo vuelve a comprobar."""

    found = list(bigquery_service.client.query(
        f"SELECT COUNT(*) AS n FROM ({_name_used_sql(_base())})",
        job_config=build_job_config(OP_REFERENCE_KEY, query_parameters=[_p("catalogo_id", catalog_id), _p("nombre_campo", name)], catalog_id=catalog_id),
    ).result())

    if found and int(found[0]["n"] or 0) > 0:
        raise rk.ReferenceKeyRejection(rk.REFERENCE_FIELD_NAME_USED)


def ensure_reference_controls(destination: dict, origin: dict, actor: dict | None) -> list[rc.Control]:
    """Controles de organizacion, origen y destino (DDL idempotente FUERA de la transaccion). El del origen ya debe existir (se creo al declarar): si falta, falla cerrado."""

    from app.services.audit_service import AuditAction, audit_service

    organization = rc.control_for(rc.SCOPE_ORGANIZATION, destination["organizacion_id"])
    origin_control = rc.control_for(rc.SCOPE_CATALOG, origin["catalogo_id"])
    destination_control = rc.control_for(rc.SCOPE_CATALOG, destination["catalogo_id"])

    for control in (origin_control, organization):
        if not rc.exists(control):
            raise rk.ReferenceKeyRejection(rk.REFERENCE_CONTROL_MISSING).about(control.name, catalog_id=destination["catalogo_id"])

    if rc.ensure(destination_control, organization_id=destination["organizacion_id"], catalog_id=destination["catalogo_id"]) and actor is not None:
        audit_service.event(
            actor, AuditAction.REFERENCE_CONTROL_CREATED, organization_id=destination["organizacion_id"], catalog_id=destination["catalogo_id"],
            resource_type="reference_control", resource_id=destination_control.name, metadata={"scope": destination_control.scope},
        )

    return rc.ordered(organization, [origin_control, destination_control])


def reference_field_steps(controls: list[rc.Control], contract: dict) -> tuple[str, list]:
    """Pasos al INICIO de la transaccion del alta del campo: controles (organizacion -> catalogos ascendentes) y comprobaciones bajo ellos: llave del origen aun declarada y del tipo,
    presentacion activa, origen activo y sin eliminacion, y que la arista destino -> origen no cierre un ciclo (CL-18)."""

    base = _base()
    steps = [rc.lock_step(control).strip() for control in controls]
    steps += [
        f"IF EXISTS ({_name_used_sql(base)}) THEN {_raise(rk.REFERENCE_FIELD_NAME_USED)} END IF;",
        f"IF NOT EXISTS (SELECT 1 FROM `{base}.catalogos` c WHERE c.catalogo_id = @ref_origen AND c.activo = TRUE AND COALESCE(c.borrado_solicitado, FALSE) = FALSE "
        f"AND c.borrado_estado IS NULL) THEN {_raise(rk.REFERENCE_CONFIG_CHANGED)} END IF;",
        f"IF NOT EXISTS (SELECT 1 FROM `{base}.catalogos_campos` k WHERE k.catalogo_id = @ref_origen AND k.campo_id = @ref_llave AND k.clave_referencia = TRUE AND k.activo = TRUE "
        f"AND UPPER(k.tipo) = @ref_tipo) THEN {_raise(rk.REFERENCE_CONFIG_CHANGED)} END IF;",
        f"IF NOT EXISTS (SELECT 1 FROM `{base}.catalogos_campos` p WHERE p.catalogo_id = @ref_origen AND p.campo_id = @ref_presentacion AND p.activo = TRUE) "
        f"THEN {_raise(rk.REFERENCE_CONFIG_CHANGED)} END IF;",
        f"WITH RECURSIVE edges AS (SELECT DISTINCT e.catalogo_id AS src, JSON_VALUE(e.referencia, '$.catalogo_id') AS dst FROM `{base}.catalogos_campos` e "
        "WHERE e.referencia IS NOT NULL), "
        "reach AS (SELECT @ref_origen AS node, 0 AS depth UNION ALL SELECT edges.dst, reach.depth + 1 FROM reach JOIN edges ON edges.src = reach.node "
        f"WHERE reach.depth < {MAX_CYCLE_DEPTH}) "
        # GoogleSQL solo admite WITH RECURSIVE en el nivel superior: la comprobacion es una sentencia propia que aborta con ERROR(). Llegar a la profundidad maxima tambien rechaza.
        f"SELECT IF(COUNTIF(reach.node = @catalogo_id OR reach.depth >= {MAX_CYCLE_DEPTH}) = 0, 'ok', ERROR('{rk.REFERENCE_CYCLE}')) AS cm_cycle FROM reach;",
    ]

    return "\n".join(steps), []


def reference_field_parameters(contract: dict, key_type: str) -> list:
    return [
        _p("ref_origen", contract["catalogo_id"]), _p("ref_llave", contract["campo_llave_id"]), _p("ref_presentacion", contract["campo_presentacion_id"]), _p("ref_tipo", key_type),
        _p("referencia", rk.serialize_contract(contract)),
    ]
