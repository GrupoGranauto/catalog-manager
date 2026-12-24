"""E3: registro durable de operaciones con fotografia (docs/adr-e3-alta-con-fotografia.md).

Tabla `operaciones_registro_imagen` de la metadata. Cada operacion (alta, reemplazo o renombrado) anota su INTENCION antes de tocar el almacenamiento y termina en la MISMA transaccion que
escribe el registro. No sabe nada de HTTP ni de FTPS.

Garantias (todas en BigQuery, no en la memoria del proceso):
  * reserva: UN solo MERGE que actualiza la fila de bloqueo e inserta si ni la operacion ni el nombre (carpeta + archivo, sin distinguir mayusculas) estan tomados. Como todas las reservas
    actualizan la misma fila, dos a la vez se serializan; sin ella podian ganar varias (E0). Sin fila de bloqueo no se reserva nada;
  * fencing: cada vez que otra ejecucion retoma una operacion abandonada sube `fence`. Confirmar exige el `fence` propio y el estado RESERVED dentro de la transaccion;
  * una operacion confirmada no vuelve a confirmarse: repetir la confirmacion tras una respuesta perdida no duplica el registro.

Rendimiento: BigQuery aborta las transacciones que chocan. Una cola por proceso ejecuta las escrituras del registro de una en una y AGRUPA las que esperan (una reserva o una transaccion para
varias). Quien va a escribir pronto se anuncia (`Seat`) y el grupo lo espera un momento. Es solo una optimizacion: entre instancias la garantia sigue siendo la de arriba, con reintentos.
Cada sentencia de una transaccion cuesta mas o menos lo mismo escriba una fila o diez (E3.1): las altas de un grupo comparten UN INSERT por tabla, y las comprobaciones son IF ... RAISE, que no
crean un trabajo interno (ASSERT si).
"""

import logging
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass, field

from google.api_core.exceptions import BadRequest, GoogleAPICallError
from google.cloud import bigquery

from app.config import settings
from app.services import reference_control as rc
from app.services import reference_keys as rk
from app.services.bigquery_service import bigquery_service
from app.services.bq_policy import OP_IMAGE_OPERATION, build_job_config

logger = logging.getLogger(__name__)

TABLE = "operaciones_registro_imagen"
LOCK_ID = "__lock__"

CREATE, REPLACE, RENAME = "CREATE", "REPLACE", "RENAME"

RESERVED = "RESERVED"                        # intencion anotada: puede haber un temporal o el archivo final
RECEIVED = "RECEIVED"                        # E3.2: recepcion persistente (datos y foto temporal verificada); cualquier instancia la termina. Sin dueno vivo = espera relevo
ABORTING = "ABORTING"                        # abandonada: ya no puede confirmar; falta retirar lo que escribio
CLEANUP_FAILED = "CLEANUP_FAILED"            # la retirada fallo demasiadas veces: solo la limpieza manual
CLEANUP_PENDING = "CLEANUP_PENDING"          # CONFIRMADA; falta mandar a la papelera la foto anterior
COMMITTED = "COMMITTED"
ABORTED = "ABORTED"
HOLDS_NAME = (RESERVED, RECEIVED, ABORTING, CLEANUP_FAILED)
SUPERSEDED = "SUPERSEDED"                    # `error_code` de la sustituida: solo se retiran sus temporales, nunca el archivo final, que la nueva puede estar usando
CONFIRMED = (COMMITTED, CLEANUP_PENDING)

LEASE_SECONDS = 180
MAX_BATCH = 10
MAX_ATTEMPTS = 8                             # E0: un aborto se resuelve con espera creciente (base 1 s)
MAX_CLEANUP_ATTEMPTS = 5
QUEUE_WAIT_SECONDS = 60
RECEIVE_GATHER_SECONDS = 1.0
RESERVE_GATHER_SECONDS = 1.0                 # lo mas que un grupo espera a quienes ya se anunciaron
CONFIRM_GATHER_SECONDS = 2.0

CHECK_FENCE = "cm_img_fence"                # la operacion ya no es de esta ejecucion (o ya termino)
CHECK_RECORD = "cm_img_record"              # el registro cambio o ya no existe
CHECK_SUPERSEDED = "cm_img_superseded"      # la operacion que se iba a sustituir ya no esta recibida, no es de esta persona o vencio

COLUMNS = (
    ("operacion_id", "STRING"), ("tipo", "STRING"), ("organizacion_id", "STRING"), ("catalogo_id", "STRING"), ("usuario_id", "STRING"), ("registro_id", "STRING"),
    ("huella", "STRING"), ("estado", "STRING"), ("fence", "INT64"), ("token", "STRING"), ("raiz", "STRING"), ("carpeta", "STRING"), ("campo", "STRING"), ("archivo", "STRING"),
    ("anterior", "STRING"), ("sha256", "STRING"), ("bytes", "INT64"), ("error_code", "STRING"), ("intentos", "INT64"),
)
TIMESTAMPS = ("lease_hasta", "creado", "actualizado")

_sleep = time.sleep


class FenceLost(Exception):
    """Otra ejecucion retomo la operacion, o ya termino: esta no escribio nada."""


class RecordChanged(Exception):
    """El registro ya no existe o su foto cambio desde que empezo la operacion: no se escribio nada."""


class QueueBusy(Exception):
    """No hubo turno a tiempo: no se envio nada."""


class Unconfirmed(Exception):
    """BigQuery no respondio de forma concluyente: hay que leer el registro."""


@dataclass
class Operation:
    operacion_id: str
    tipo: str
    organizacion_id: str
    catalogo_id: str
    usuario_id: str
    registro_id: str
    huella: str
    raiz: str
    carpeta: str
    campo: str
    archivo: str
    anterior: str | None = None
    sha256: str | None = None
    bytes: int | None = None
    estado: str = RESERVED
    fence: int = 1
    token: str = field(default_factory=lambda: uuid.uuid4().hex)
    error_code: str | None = None
    intentos: int = 0
    lease_vencida: bool = False
    reemplaza: str | None = None                 # E3.2: operacion que esta sustituye; solo cuenta en la reserva (no es columna): su nombre no la bloquea

    def struct(self):
        return bigquery.StructQueryParameter(None, *[bigquery.ScalarQueryParameter(name, kind, getattr(self, name)) for name, kind in COLUMNS], bigquery.ScalarQueryParameter("reemplaza", "STRING", self.reemplaza))


@dataclass(frozen=True)
class Reservation:
    """`new`: esta ejecucion la creo. `existing`: ya habia una operacion con ese id. `name_taken`: otra operacion (en `operation`) tiene el nombre."""

    kind: str
    operation: Operation


def table() -> str:
    return f"{settings.google_cloud_project}.{settings.catalog_manager_dataset}.{TABLE}"


def _p(name, value, kind="STRING"):
    return bigquery.ScalarQueryParameter(name, kind, value)


def _states(values) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _config(params, kind="dml"):
    return build_job_config(OP_IMAGE_OPERATION, query_parameters=params, kind=kind)


def _run(sql: str, config_factory):
    """Un job de escritura. Solo se repite tras un aborto por concurrencia, que no deja nada escrito."""

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            job = bigquery_service.client.query(sql, job_config=config_factory(), job_retry=None)
            job.result()

            return job
        except GoogleAPICallError as error:
            if not rc.is_serialization_abort(error) or attempt == MAX_ATTEMPTS:
                raise

            logger.info("image_journal_retry attempt=%s", attempt)
            _sleep(random.uniform(0.5, 1.0) * min(attempt, 4))


# --- cola por proceso ------------------------------------------------------------------------------------------------------------


class _Slot:
    __slots__ = ("item", "value", "error", "done")

    def __init__(self, item):
        self.item, self.value, self.error, self.done = item, None, None, False


class Seat:
    """Anuncio de que esta ejecucion entregara algo pronto a la cola. Se usa con `with`: al salir (o al entregar) deja de esperarse, pase lo que pase."""

    def __init__(self, queue):
        self._queue, self._open = queue, True

        with queue._mutex:
            queue._expected += 1

    def close(self):
        with self._queue._mutex:
            if self._open:
                self._open = False
                self._queue._expected -= 1
                self._queue._mutex.notify_all()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class GroupQueue:
    """Quien obtiene el turno ejecuta de una vez lo que haya en espera; los demas recogen su resultado. `turn` se comparte: nunca hay dos escrituras del registro a la vez en el proceso.
    Antes de pedir el turno se espera, como mucho `gather_seconds`, a quienes se anunciaron. Sin nadie anunciado no hay espera."""

    def __init__(self, run, turn, gather_seconds: float = 0.0):
        self._run, self._turn, self._mutex, self._waiting, self._expected, self._gather = run, turn, threading.Condition(), [], 0, gather_seconds

    def submit(self, item, seat: Seat | None = None):
        slot = _Slot(item)

        with self._mutex:
            self._waiting.append(slot)

            if seat is not None:
                seat.close()                         # mismo candado: nadie ve el anuncio retirado sin ver la entrega

            self._mutex.notify_all()
            self._mutex.wait_for(lambda: self._expected == 0 or len(self._waiting) >= MAX_BATCH or slot not in self._waiting, timeout=self._gather)

        if not self._turn.acquire(timeout=QUEUE_WAIT_SECONDS):
            with self._mutex:
                if slot in self._waiting:
                    self._waiting.remove(slot)
                    raise QueueBusy()

            self._turn.acquire()                     # ya la tomo otra ejecucion: hay que conocer su resultado

        try:
            while not slot.done:
                with self._mutex:
                    batch, self._waiting = self._waiting[:MAX_BATCH], self._waiting[MAX_BATCH:]
                    self._mutex.notify_all()

                self._execute(batch)
        finally:
            self._turn.release()

        if slot.error is not None:
            raise slot.error

        return slot.value

    def _execute(self, batch):
        try:
            results = self._run([slot.item for slot in batch])
        except BaseException as error:  # noqa: BLE001 - cada espera recibe el fallo; ninguna se queda colgada
            results = [error] * len(batch)

        for slot, result in zip(batch, results, strict=True):
            if isinstance(result, BaseException):
                slot.error = result
            else:
                slot.value = result

            slot.done = True


# --- lectura ---------------------------------------------------------------------------------------------------------------------


def _from_row(row) -> Operation:
    values = {name: row[name] for name, _ in COLUMNS}

    return Operation(**values, lease_vencida=bool(row["lease_vencida"]))


def _select(where: str, params: list, suffix: str = "", extra: str = "", rows_out: bool = False) -> list:
    names = ", ".join(name for name, _ in COLUMNS)
    rows = bigquery_service.client.query(
        f"SELECT {names}, lease_hasta < CURRENT_TIMESTAMP() AS lease_vencida{extra} FROM `{table()}` WHERE operacion_id != '{LOCK_ID}' AND ({where}) {suffix}", job_config=_config(params, "read"),
    ).result()

    return [(_from_row(row), row) if rows_out else _from_row(row) for row in rows]


def get(operacion_id: str) -> Operation | None:
    found = _select("operacion_id = @id", [_p("id", operacion_id)])

    return found[0] if found else None


def holder(carpeta: str, archivo: str) -> Operation | None:
    """Operacion sin terminar que tiene ese nombre (subidas, renombrados y limpieza de los caminos de siempre tambien la consultan)."""

    found = _select(f"estado IN ({_states(HOLDS_NAME)}) AND carpeta = @carpeta AND LOWER(archivo) = LOWER(@archivo)", [_p("carpeta", carpeta), _p("archivo", archivo)])

    return found[0] if found else None


def abandoned(limit: int, create_grace_seconds: int, include_failed: bool = False) -> list[Operation]:
    """Operaciones sin terminar cuyo plazo vencio. Un alta o un reemplazo esperan ademas `create_grace_seconds`: la persona puede estar reintentando."""

    states = (ABORTING, CLEANUP_PENDING) + ((CLEANUP_FAILED,) if include_failed else ())

    return _select(
        f"(estado IN ({_states(states)}) OR (estado = '{RESERVED}' AND tipo = '{RENAME}')) AND lease_hasta < CURRENT_TIMESTAMP()"
        f" OR estado = '{RESERVED}' AND lease_hasta < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @gracia SECOND)",
        [_p("gracia", create_grace_seconds, "INT64")], f"ORDER BY actualizado LIMIT {int(limit)}",
    )


# --- reserva ---------------------------------------------------------------------------------------------------------------------


def reserve_sql() -> str:
    names = [name for name, _ in COLUMNS]
    nulls = ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in COLUMNS[1:])
    ref = f"`{table()}`"

    return f"""MERGE {ref} T
USING (
  SELECT '{LOCK_ID}' AS operacion_id, {nulls}
  UNION ALL
  SELECT {', '.join('c.' + name for name in names)} FROM UNNEST(@operaciones) c
  WHERE EXISTS (SELECT 1 FROM {ref} l WHERE l.operacion_id = '{LOCK_ID}')
    AND NOT EXISTS (SELECT 1 FROM {ref} o WHERE o.operacion_id = c.operacion_id)
    AND NOT EXISTS (SELECT 1 FROM {ref} o WHERE o.estado IN ({_states(HOLDS_NAME)}) AND o.carpeta = c.carpeta AND LOWER(o.archivo) = LOWER(c.archivo) AND (c.reemplaza IS NULL OR o.operacion_id != c.reemplaza))
) S
ON T.operacion_id = S.operacion_id
WHEN MATCHED AND S.operacion_id = '{LOCK_ID}' THEN UPDATE SET fence = T.fence + 1, actualizado = CURRENT_TIMESTAMP()
WHEN NOT MATCHED AND S.operacion_id != '{LOCK_ID}' THEN
  INSERT ({', '.join(names)}, {', '.join(TIMESTAMPS)})
  VALUES ({', '.join('S.' + name for name in names)}, TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL {LEASE_SECONDS} SECOND), CURRENT_TIMESTAMP(), CURRENT_TIMESTAMP())"""


def _reserve_batch(operations: list[Operation]) -> list:
    """Dentro del mismo grupo tambien puede haber ids o nombres repetidos: solo compite el primero."""

    results: list = [None] * len(operations)
    ids, names, candidates = {}, {}, []

    for index, operation in enumerate(operations):
        name = (operation.carpeta, operation.archivo.lower())

        if operation.operacion_id in ids:
            results[index] = ("existing", ids[operation.operacion_id])
        elif name in names:
            results[index] = ("name_taken", names[name])
        else:
            ids[operation.operacion_id] = names[name] = operation
            candidates.append(operation)

    failure = None

    try:
        job = _run(reserve_sql(), lambda: _config([bigquery.ArrayQueryParameter("operaciones", "STRUCT", [item.struct() for item in candidates])]))
        written = job.num_dml_affected_rows

        if written == 0:
            raise RuntimeError("operaciones_registro_imagen no tiene la fila de bloqueo: falta la migracion")
    except GoogleAPICallError as error:
        failure, written = error, None                # pudo escribirse: decide la lectura

    if written == len(candidates) + 1:
        won = {item.operacion_id: Reservation("new", item) for item in candidates}
    else:
        won = _read_reservations(candidates, failure)

    for index, operation in enumerate(operations):
        if results[index] is None:
            results[index] = won[operation.operacion_id]
        else:
            kind, first = results[index]
            outcome = won[first.operacion_id]

            if isinstance(outcome, BaseException):
                results[index] = outcome
            elif outcome.kind == "new":
                results[index] = Reservation(kind, first)
            elif outcome.kind == "existing" and kind == "name_taken" and outcome.operation.estado not in HOLDS_NAME:
                results[index] = Unconfirmed()        # el nombre quedo libre tras este lote: se repite con la misma clave
            else:
                results[index] = outcome

    return results


def _read_reservations(candidates: list[Operation], failure) -> dict:
    params = [bigquery.ArrayQueryParameter("ids", "STRING", [item.operacion_id for item in candidates]),
              bigquery.ArrayQueryParameter("nombres", "STRING", [item.carpeta + item.archivo.lower() for item in candidates])]

    try:
        rows = _select(f"operacion_id IN UNNEST(@ids) OR (estado IN ({_states(HOLDS_NAME)}) AND CONCAT(carpeta, LOWER(archivo)) IN UNNEST(@nombres))", params)
    except GoogleAPICallError as error:
        return {item.operacion_id: failure or error for item in candidates}

    by_id = {row.operacion_id: row for row in rows}
    holders = [row for row in rows if row.estado in HOLDS_NAME]
    found = {}

    for item in candidates:
        row = by_id.get(item.operacion_id)
        # La que esta sustituye no le bloquea el nombre: quien lo tiene es otra (p. ej. una sustituida anterior aun sin limpiar).
        other = next((held for held in holders if (held.carpeta, held.archivo.lower()) == (item.carpeta, item.archivo.lower()) and held.operacion_id != item.reemplaza), None)

        if row is not None:
            found[item.operacion_id] = Reservation("new" if row.token == item.token else "existing", row)
        elif other is not None and failure is None:
            found[item.operacion_id] = Reservation("name_taken", other)
        else:
            found[item.operacion_id] = failure or Unconfirmed()

    return found


# --- confirmacion ----------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Commit:
    """Escritura del registro que confirma la operacion. `write` = salida de catalog_service.prepare_record_insert / prepare_image_update; `audit` = audit_service.insert_parts o None."""

    operation: Operation
    write: dict
    audit: dict | None = None
    state: str = COMMITTED
    deferred: bool = False                       # E3.2: la operacion esta RECEIVED y debe seguir vigente; su `datos` se vacia al cerrar


_PARAMETER = re.compile(r"(?<!@)@([A-Za-z_]\w*)")


def _scoped(prefix: str, sql: str, params: list) -> tuple[str, list]:
    names = {param.name for param in params}

    return (
        _PARAMETER.sub(lambda match: f"@{prefix}{match.group(1)}" if match.group(1) in names else match.group(0), sql).strip().rstrip(";") + ";",
        [bigquery.ScalarQueryParameter(f"{prefix}{param.name}", param.type_, param.value) for param in params],
    )


def _insert_sql(prefix: str, inserts: list[dict]) -> tuple[str, list]:
    """UN INSERT con todas las filas (`inserts`: piezas de la MISMA tabla). Una columna que una fila no trae recibe su valor por omision, igual que si no se nombrara."""

    columns = list(dict.fromkeys(column for item in inserts for column in item["columns"]))
    rows, params = [], []

    for index, item in enumerate(inserts):
        names, scope = {param.name for param in item["params"]}, f"{prefix}{index}_"
        values = dict(zip(item["columns"], item["values"], strict=True))
        rows.append("(" + ", ".join(
            _PARAMETER.sub(lambda match: f"@{scope}{match.group(1)}" if match.group(1) in names else match.group(0), values[column]) if column in values else "DEFAULT"       # noqa: B023
            for column in columns
        ) + ")")
        params += [bigquery.ScalarQueryParameter(f"{scope}{param.name}", param.type_, param.value) for param in item["params"]]

    return f"INSERT INTO `{inserts[0]['table']}` ({', '.join(columns)}) VALUES {', '.join(rows)};", params


def _check_rows(expected: int, message: str) -> str:
    return f"IF @@row_count != {int(expected)} THEN RAISE USING MESSAGE = '{message}'; END IF;"


def _finish_sql(commits: list[Commit]) -> tuple[str, list]:
    """Cierra las operaciones en el registro y exige que TODAS sigan siendo de esta ejecucion."""

    rows = [bigquery.StructQueryParameter(None, _p("id", item.operation.operacion_id), _p("fence", item.operation.fence, "INT64"), _p("estado", item.state)) for item in commits]

    if commits[0].deferred:
        assert all(item.deferred for item in commits), "un lote no mezcla altas diferidas con las demas"

        return (
            f"UPDATE `{table()}` T SET estado = S.estado, error_code = NULL, datos = NULL, actualizado = CURRENT_TIMESTAMP(), lease_hasta = CURRENT_TIMESTAMP() FROM UNNEST(@img_fin) S"
            f" WHERE T.operacion_id = S.id AND T.fence = S.fence AND T.estado = '{RECEIVED}' AND T.vence_en > CURRENT_TIMESTAMP();\n{_check_rows(len(commits), CHECK_FENCE)}",
            [bigquery.ArrayQueryParameter("img_fin", "STRUCT", rows)],
        )

    return (
        f"UPDATE `{table()}` T SET estado = S.estado, error_code = NULL, actualizado = CURRENT_TIMESTAMP(), lease_hasta = CURRENT_TIMESTAMP() FROM UNNEST(@img_fin) S"
        f" WHERE T.operacion_id = S.id AND T.fence = S.fence AND T.estado = '{RESERVED}';\n{_check_rows(len(commits), CHECK_FENCE)}",
        [bigquery.ArrayQueryParameter("img_fin", "STRUCT", rows)],
    )


def confirm_script(commits: list[Commit]) -> tuple[str, list]:
    """Fin de las operaciones, altas (un INSERT por tabla), cambios de registros existentes (uno por uno, cada uno con su comprobacion) y auditoria (un INSERT). Todo o nada."""

    finish, params = _finish_sql(commits)
    body, tables = [finish], {}

    for index, item in enumerate(commits):
        insert = item.write.get("insert")

        if insert is not None:
            tables.setdefault(insert["table"], []).append(insert)
            continue

        sql, own = _scoped(f"r{index}_", item.write["query"], item.write["job_config"]().query_parameters)
        body += [sql, _check_rows(1, CHECK_RECORD)]
        params += own

    audits = [item.audit for item in commits if item.audit is not None]

    for prefix, inserts in [(f"i{index}_", inserts) for index, inserts in enumerate(tables.values())] + ([("a", audits)] if audits else []):
        sql, own = _insert_sql(prefix, inserts)
        body.append(sql)
        params += own

    return "BEGIN TRANSACTION;\n" + "\n".join(body) + "\nCOMMIT TRANSACTION;", params


def _confirm_guarded(commit: Commit) -> None:
    """Catalogo con llave o referencias: su propio script, con el cierre de la operacion como ultimos pasos de la MISMA transaccion."""

    from app.services import reference_guard

    script = commit.write["guarded"]
    finish, params = _finish_sql([commit])
    extra = list(params)
    steps = [finish]

    if commit.audit is not None:
        sql, own = _insert_sql("a", [commit.audit])
        steps.append(sql)
        extra += own

    script.steps = [step for step in script.steps if step[1].get("kind") != "image_operation"] + [("\n".join(steps), {"kind": "image_operation"})]
    script.params = [param for param in script.params if not param.name.startswith(("img_", "a0_"))] + extra
    reference_guard.execute(script, commit.write["plain_config"])


def _confirm_one(commit: Commit):
    try:
        if commit.write.get("guarded") is not None:
            _confirm_guarded(commit)
        else:
            sql, params = confirm_script([commit])
            _run(sql, lambda: _config(params))

        return True
    except GoogleAPICallError as error:
        text = str(error)

        if CHECK_RECORD in text:
            return RecordChanged()

        # Sin respuesta concluyente, o la operacion ya no estaba RESERVED: pudo confirmarla un envio anterior de esta misma ejecucion. Solo el registro lo sabe.
        try:
            current = get(commit.operation.operacion_id)
        except GoogleAPICallError:
            return Unconfirmed()

        if current is not None and current.estado in CONFIRMED and current.fence == commit.operation.fence:
            return True

        if CHECK_FENCE in text:
            return FenceLost()

        return error if isinstance(error, BadRequest) and not rc.is_serialization_abort(error) else Unconfirmed()
    except rk.ReferenceKeyRejection as rejection:
        return rejection
    except Exception:  # noqa: BLE001 - corte de transporte u otro fallo sin clasificar: pudo confirmarse, asi que decide la lectura del registro
        logger.error("image_journal_confirm_failed", exc_info=True)

        return Unconfirmed()


def _confirm_batch(commits: list[Commit]) -> list:
    plain = [item for item in commits if item.write.get("guarded") is None]
    results = {}

    # Las diferidas y las de siempre cierran con otra sentencia: cada clase en su propia transaccion.
    for group in ([item for item in plain if item.deferred], [item for item in plain if not item.deferred]):
        if len(group) > 1:
            sql, params = confirm_script(group)

            try:
                _run(sql, lambda: _config(params))                     # noqa: B023
                results.update({id(item): True for item in group})
            except GoogleAPICallError:
                logger.info("image_journal_batch_split size=%s", len(group))       # una no pudo: cada una decide por su cuenta

    return [results.get(id(item)) or _confirm_one(item) for item in commits]


# --- transiciones de una sola operacion --------------------------------------------------------------------------------------------


def _update_batch(statements: list) -> list:
    results = []

    for sql, params in statements:
        try:
            results.append(_run(sql, lambda: _config(params)).num_dml_affected_rows == 1)      # noqa: B023 - se usa en esta vuelta
        except GoogleAPICallError as error:
            results.append(error)

    return results


_turn = threading.Lock()
_reservations = GroupQueue(lambda batch: _reserve_batch(batch), _turn, RESERVE_GATHER_SECONDS)
_confirmations = GroupQueue(lambda batch: _confirm_batch(batch), _turn, CONFIRM_GATHER_SECONDS)
_updates = GroupQueue(lambda batch: _update_batch(batch), _turn)


def expect_reservation() -> Seat:
    return Seat(_reservations)


def expect_confirmation() -> Seat:
    return Seat(_confirmations)


def reserve(operation: Operation, seat: Seat | None = None) -> Reservation:
    return _reservations.submit(operation, seat)


def confirm(commit: Commit, seat: Seat | None = None) -> None:
    """Termina cuando el registro quedo escrito. FenceLost / RecordChanged / un rechazo: nada escrito. Unconfirmed: no se sabe."""

    _confirmations.submit(commit, seat)


def take_over(operation: Operation, to_state: str | None = None, sha256: str | None = None) -> Operation | None:
    """Retoma una operacion cuyo plazo vencio, o None si otra ejecucion se adelanto (el job termina bien con 0 filas: solo cuentan las filas)."""

    fence, state, token = operation.fence + 1, to_state or operation.estado, uuid.uuid4().hex
    sql = (
        f"UPDATE `{table()}` SET fence = @siguiente, token = @token, estado = @estado, sha256 = COALESCE(@sha, sha256), intentos = intentos + 1, actualizado = CURRENT_TIMESTAMP(),"
        f" lease_hasta = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL {LEASE_SECONDS} SECOND)"
        " WHERE operacion_id = @id AND fence = @fence AND estado = @desde AND lease_hasta <= CURRENT_TIMESTAMP()"
    )
    params = [_p("siguiente", fence, "INT64"), _p("token", token), _p("estado", state), _p("sha", sha256), _p("id", operation.operacion_id), _p("fence", operation.fence, "INT64"),
              _p("desde", operation.estado)]

    if not _updates.submit((sql, params)):
        return None

    return Operation(**{**operation.__dict__, "fence": fence, "token": token, "estado": state, "sha256": sha256 or operation.sha256, "intentos": operation.intentos + 1, "lease_vencida": False})


def move(operation: Operation, to_state: str, error_code: str | None = None) -> bool:
    """Cambio de estado de la ejecucion que tiene la operacion. Libera el plazo: lo que siga puede retomarlo cualquiera."""

    sql = (
        f"UPDATE `{table()}` SET estado = @estado, error_code = @error, actualizado = CURRENT_TIMESTAMP(), lease_hasta = CURRENT_TIMESTAMP()"
        " WHERE operacion_id = @id AND fence = @fence AND estado = @desde"
    )
    params = [_p("estado", to_state), _p("error", error_code), _p("id", operation.operacion_id), _p("fence", operation.fence, "INT64"), _p("desde", operation.estado)]

    if not _updates.submit((sql, params)):
        return False

    operation.estado = to_state

    return True


def release(operation: Operation, error_code: str) -> None:
    """Conserva la operacion y suelta el plazo: la misma clave puede retomarla enseguida. Si falla, el plazo vence solo."""

    try:
        move(operation, operation.estado, error_code)
    except (GoogleAPICallError, QueueBusy):
        logger.warning("image_journal_release_failed")


# --- E3.2: recepcion persistente ---------------------------------------------------------------------------------------------------
#
# `RECEIVED` = la fila ya guarda los datos del registro (`datos`) y la foto temporal quedo verificada en el almacenamiento. Desde ahi cualquier instancia termina la operacion: no hace falta la memoria
# del proceso que la recibio. La vigencia (`vence_en`) la fija el reloj de BigQuery una sola vez y la confirmacion la exige; `datos` se vacia en la misma sentencia que cierra la operacion.


class SupersedeRejected(Exception):
    """La operacion que se iba a sustituir ya no se puede sustituir (se confirmo, se cancelo, vencio o no es de esta persona). No se escribio nada."""


@dataclass(frozen=True)
class Received:
    datos: str | None
    vencida: bool
    vence_en: object                   # datetime guardado, sin recalcular: la sustitucion exige que sea identico


@dataclass(frozen=True)
class Pending:
    operation: Operation
    lease_en: int                      # segundos hasta que venza el plazo de quien la tiene (0 si ya vencio)
    vencida: bool                      # ya paso su vigencia
    datos: str | None = None


def _receive_batch(items: list) -> list:
    """items: (operacion, datos, vigencia en segundos). Un UPDATE para todas; solo cuentan las filas que seguian RESERVED con su `fence`."""

    rows = [bigquery.StructQueryParameter(None, _p("id", op.operacion_id), _p("fence", op.fence, "INT64"), _p("datos", datos)) for op, datos, _ in items]
    sql = (
        f"UPDATE `{table()}` T SET estado = '{RECEIVED}', datos = S.datos, vence_en = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL @vigencia SECOND), error_code = NULL, actualizado = CURRENT_TIMESTAMP(),"
        f" lease_hasta = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL {LEASE_SECONDS} SECOND) FROM UNNEST(@rec) S"
        f" WHERE T.operacion_id = S.id AND T.fence = S.fence AND T.estado = '{RESERVED}'"
    )

    try:
        job = _run(sql, lambda: _config([bigquery.ArrayQueryParameter("rec", "STRUCT", rows), _p("vigencia", items[0][2], "INT64")]))

        if job.num_dml_affected_rows == len(items):
            return [True] * len(items)
    except GoogleAPICallError:
        pass                                                       # pudo escribirse: decide la lectura

    results: list = []

    for op, _, _ in items:
        try:
            current = get(op.operacion_id)
        except GoogleAPICallError:
            results.append(Unconfirmed())
            continue

        results.append(current is not None and current.estado == RECEIVED and current.fence == op.fence)

    return results


@dataclass(frozen=True)
class Supersede:
    operation: Operation               # la nueva, RESERVED
    datos: str
    old_id: str
    old_vence: object                  # datetime: la vigencia de la anterior, que se conserva


def _supersede_one(item: Supersede) -> bool:
    """UNA transaccion: la nueva queda RECEIVED con la vigencia de la anterior Y la anterior pasa a ABORTING, o no cambia nada. Si la anterior se confirmo antes, esta transaccion falla."""

    op, ref = item.operation, f"`{table()}`"
    sql = (
        f"BEGIN TRANSACTION;\n"
        f"UPDATE {ref} SET estado = '{RECEIVED}', datos = @datos, vence_en = @vence, error_code = NULL, actualizado = CURRENT_TIMESTAMP(),"
        f" lease_hasta = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL {LEASE_SECONDS} SECOND) WHERE operacion_id = @id AND fence = @fence AND estado = '{RESERVED}';\n"
        f"{_check_rows(1, CHECK_FENCE)}\n"
        f"UPDATE {ref} SET estado = '{ABORTING}', fence = fence + 1, token = @token_viejo, error_code = '{SUPERSEDED}', datos = NULL, actualizado = CURRENT_TIMESTAMP(), lease_hasta = CURRENT_TIMESTAMP()"
        f" WHERE operacion_id = @viejo AND estado = '{RECEIVED}' AND usuario_id = @usuario AND organizacion_id = @org AND catalogo_id = @cat AND vence_en = @vence AND vence_en > CURRENT_TIMESTAMP();\n"
        f"{_check_rows(1, CHECK_SUPERSEDED)}\n"
        f"COMMIT TRANSACTION;"
    )
    params = [_p("datos", item.datos), bigquery.ScalarQueryParameter("vence", "TIMESTAMP", item.old_vence), _p("id", op.operacion_id), _p("fence", op.fence, "INT64"), _p("token_viejo", uuid.uuid4().hex),
              _p("viejo", item.old_id), _p("usuario", op.usuario_id), _p("org", op.organizacion_id), _p("cat", op.catalogo_id)]

    try:
        _run(sql, lambda: _config(params))

        return True
    except GoogleAPICallError as error:
        text = str(error)

        if CHECK_SUPERSEDED in text:
            raise SupersedeRejected() from None

        if CHECK_FENCE in text:
            raise FenceLost() from None

        try:
            current = get(op.operacion_id)
        except GoogleAPICallError:
            raise Unconfirmed() from None

        if current is not None and current.estado == RECEIVED and current.fence == op.fence:
            return True

        raise Unconfirmed() from None


_receptions = GroupQueue(lambda batch: _receive_batch(batch), _turn, RECEIVE_GATHER_SECONDS)
_supersedes = GroupQueue(lambda batch: [_one(_supersede_one, item) for item in batch], _turn)


def _one(function, item):
    try:
        return function(item)
    except BaseException as error:  # noqa: BLE001 - cada espera recibe su propio fallo
        return error


def expect_reception() -> Seat:
    return Seat(_receptions)


def receive(operation: Operation, datos: str, vigencia_seconds: int, seat: Seat | None = None) -> None:
    """RESERVED a RECEIVED con la vigencia fijada por BigQuery. FenceLost: otra ejecucion la tiene; Unconfirmed: se lee la operacion."""

    if not _receptions.submit((operation, datos, vigencia_seconds), seat):
        raise FenceLost()

    operation.estado = RECEIVED


def receive_superseding(operation: Operation, datos: str, old: Operation, old_vence) -> None:
    """Como `receive`, y en la MISMA transaccion la operacion anterior se cancela. SupersedeRejected: nada cambio."""

    _supersedes.submit(Supersede(operation, datos, old.operacion_id, old_vence))
    operation.estado = RECEIVED


def cancel_unowned(operacion_id: str, code: str, usuario_id: str | None = None, only_expired: bool = False) -> bool:
    """Cancelacion definitiva de una RECEIVED por quien NO la tiene (permiso retirado, vencida, sustituida...). Sube el `fence` (quien la tuviera ya no puede confirmar), vacia `datos` y deja el plazo
    vencido para que la limpieza la tome. False: ya no estaba RECEIVED (o no es de esa persona, o aun no vence)."""

    sql = (
        f"UPDATE `{table()}` SET estado = '{ABORTING}', fence = fence + 1, token = @token, error_code = @codigo, datos = NULL, actualizado = CURRENT_TIMESTAMP(), lease_hasta = CURRENT_TIMESTAMP()"
        f" WHERE operacion_id = @id AND estado = '{RECEIVED}'" + (" AND usuario_id = @usuario" if usuario_id else "") + (" AND vence_en <= CURRENT_TIMESTAMP()" if only_expired else "")
    )
    params = [_p("token", uuid.uuid4().hex), _p("codigo", code), _p("id", operacion_id)] + ([_p("usuario", usuario_id)] if usuario_id else [])

    return bool(_updates.submit((sql, params)))


def save_data(operation: Operation, datos: str) -> bool:
    """Reescribe `datos` (ventana de reintentos, reanudaciones). Solo quien tiene la operacion."""

    sql = f"UPDATE `{table()}` SET datos = @datos, actualizado = CURRENT_TIMESTAMP() WHERE operacion_id = @id AND fence = @fence AND estado = '{RECEIVED}'"
    params = [_p("datos", datos), _p("id", operation.operacion_id), _p("fence", operation.fence, "INT64")]

    return bool(_updates.submit((sql, params)))


@dataclass(frozen=True)
class Replaceable:
    operation: Operation
    vencida: bool
    vence_en: object


def load_replaceable(operacion_id: str) -> Replaceable | None:
    """La operacion y su vigencia en UNA lectura, sin traer `datos`. La transaccion de la sustitucion vuelve a comprobarlo todo."""

    found = _select("operacion_id = @id", [_p("id", operacion_id)], extra=", vence_en, vence_en < CURRENT_TIMESTAMP() AS vencida", rows_out=True)

    return Replaceable(found[0][0], bool(found[0][1]["vencida"]), found[0][1]["vence_en"]) if found else None


def load_received(operacion_id: str) -> Received | None:
    rows = list(bigquery_service.client.query(
        f"SELECT datos, vence_en < CURRENT_TIMESTAMP() AS vencida, vence_en FROM `{table()}` WHERE operacion_id = @id AND estado = '{RECEIVED}'",
        job_config=_config([_p("id", operacion_id)], "read"),
    ).result())

    return Received(rows[0]["datos"], bool(rows[0]["vencida"]), rows[0]["vence_en"]) if rows else None


_PENDING_EXTRA = ", GREATEST(TIMESTAMP_DIFF(lease_hasta, CURRENT_TIMESTAMP(), SECOND), 0) AS lease_en, vence_en < CURRENT_TIMESTAMP() AS vencida, datos"


def pending_received(limit: int) -> list[Pending]:
    """Las recibidas sin terminar y las sustituidas con la limpieza pendiente, las mas proximas a vencer primero. UNA lectura: quien arranca decide con ella, sin consultas periodicas."""

    where = f"estado = '{RECEIVED}' OR (estado = '{ABORTING}' AND error_code = '{SUPERSEDED}')"
    found = _select(where, [], f"ORDER BY vence_en LIMIT {int(limit)}", extra=_PENDING_EXTRA, rows_out=True)

    return [Pending(op, int(row["lease_en"] or 0), bool(row["vencida"])) for op, row in found]


def user_received(usuario_id: str, catalogo_id: str, limit: int = 10) -> list[Pending]:
    """Las recibidas de UNA persona en UN catalogo (entre dispositivos). Incluye `datos` para devolver su clave."""

    found = _select(f"estado = '{RECEIVED}' AND tipo = '{CREATE}' AND usuario_id = @usuario AND catalogo_id = @catalogo", [_p("usuario", usuario_id), _p("catalogo", catalogo_id)],
                    f"ORDER BY vence_en LIMIT {int(limit)}", extra=_PENDING_EXTRA, rows_out=True)

    return [Pending(op, int(row["lease_en"] or 0), bool(row["vencida"]), row["datos"]) for op, row in found]
