"""CAT-LOOKUP, etapa 5: puntos de integracion con CAT-OBJETIVOS (dimensiones de referencia). Modulo PURO: sin BigQuery ni FastAPI.

Diseno: ADR-LK-001 §9 y §19 (CL-15, CL-F5). OBJ NO crea un mecanismo paralelo: una dimension es un campo REFERENCIA (contrato `referencia` v1) y usa la misma validacion de existencia,
el mismo endpoint de opciones y la misma regla de borrado protegido. Este modulo ofrece lo que OBJ necesita sin implementar su motor de planes (que no existe todavia):

  * Instantanea (CL-15): `snapshot_cell` congela llave, presentacion y estado de UNA dimension al publicar un lote, junto con los ids del contrato. Es un valor inmutable y serializable
    (`to_json` / `from_json` estrictos): cambios posteriores en el origen no lo alteran porque no guarda ninguna referencia viva. Solo se congela una referencia VALIDA (estado OK).
  * Consumidores externos (CL-F5): quien conserve datos que dependan de un catalogo origen (p. ej. lotes publicados de OBJ) registra una funcion de conteo. Su total se suma a las
    referencias entrantes, de modo que retirar la llave y eliminar el catalogo se bloquean (409 REFERENCE_IN_USE) igual que con un campo REFERENCIA. Sin consumidores registrados el
    comportamiento es exactamente el de la etapa 4. Un consumidor que falla BLOQUEA (falla cerrado): nunca se asume "sin uso".
  * Catalogos de objetivos como destino: un campo REFERENCIA es un campo normal y activo de su tipo fisico (STRING o INT64): cuenta para los requisitos de objetivos como cualquier otro
    campo normal y las reglas de objetivos no cambian. Un catalogo de objetivos nunca es ORIGEN (la llave exige catalogo normal).
"""

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from app.services import reference_keys as rk

SNAPSHOT_VERSION = 1
SNAPSHOT_KEYS = frozenset({"v", "catalogo_id", "campo_llave_id", "campo_presentacion_id", "llave", "presentacion"})
STATE_OK = "OK"

REFERENCE_SNAPSHOT_INVALID = "REFERENCE_SNAPSHOT_INVALID"


class SnapshotRejected(ValueError):
    """La referencia no puede congelarse (estado distinto de OK, contrato o valores invalidos). `code` es estable; el mensaje es para el usuario."""

    code = REFERENCE_SNAPSHOT_INVALID


@dataclass(frozen=True)
class DimensionSnapshot:
    """Instantanea inmutable de una dimension de referencia: ids del contrato v1 y los valores congelados (llave y presentacion)."""

    catalogo_id: str
    campo_llave_id: str
    campo_presentacion_id: str
    llave: str | int
    presentacion: str

    def to_dict(self) -> dict:
        return {
            "v": SNAPSHOT_VERSION,
            "catalogo_id": self.catalogo_id,
            "campo_llave_id": self.campo_llave_id,
            "campo_presentacion_id": self.campo_presentacion_id,
            "llave": self.llave,
            "presentacion": self.presentacion,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _text(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SnapshotRejected(f"La instantánea necesita {what}.")

    return value


def snapshot_cell(contract: Mapping, key, cell: Mapping | None) -> DimensionSnapshot:
    """Congela una dimension. `contract` es el contrato `referencia` v1 del campo (se valida con la misma funcion de las etapas anteriores), `key` el valor guardado en el registro y
    `cell` el `{presentacion, estado}` que la lectura gestionada (`_referencias`) calculo para ese registro. Solo un estado OK es publicable: vacia, no encontrada, repetida en el origen o
    inactiva se rechazan, de modo que un lote nunca congela una referencia rota."""

    try:
        contract = rk.validate_contract(dict(contract))
    except rk.ReferenceKeyRejection as error:
        raise SnapshotRejected("La configuración de la dimensión no es válida.") from error

    if not isinstance(cell, Mapping) or cell.get("estado") != STATE_OK:
        raise SnapshotRejected("Solo se puede publicar una dimensión con referencia válida.")

    if isinstance(key, bool) or not isinstance(key, (str, int)) or (isinstance(key, str) and not key.strip()):
        raise SnapshotRejected("La instantánea necesita la llave de la dimensión.")

    return DimensionSnapshot(
        catalogo_id=contract["catalogo_id"],
        campo_llave_id=contract["campo_llave_id"],
        campo_presentacion_id=contract["campo_presentacion_id"],
        llave=key,
        presentacion=_text(cell.get("presentacion"), "la presentación"),
    )


def from_json(raw: str | Mapping) -> DimensionSnapshot:
    """Lee una instantanea guardada. Estricta: version conocida, claves exactas y tipos validos (una instantanea alterada o de otra version se rechaza)."""

    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError) as error:
        raise SnapshotRejected("La instantánea no es legible.") from error

    if not isinstance(data, dict) or set(data) != SNAPSHOT_KEYS or data.get("v") != SNAPSHOT_VERSION:
        raise SnapshotRejected("La instantánea no es válida.")

    key = data["llave"]

    if isinstance(key, bool) or not isinstance(key, (str, int)):
        raise SnapshotRejected("La instantánea no es válida.")

    try:
        rk.validate_contract({"v": rk.CONTRACT_VERSION, **{name: data[name] for name in ("catalogo_id", "campo_llave_id", "campo_presentacion_id")}})
    except rk.ReferenceKeyRejection as error:
        raise SnapshotRejected("La instantánea no es válida.") from error

    return DimensionSnapshot(data["catalogo_id"], data["campo_llave_id"], data["campo_presentacion_id"], key, _text(data["presentacion"], "la presentación"))


# --- consumidores externos de un catalogo origen (CL-F5) ------------------------------------------------------------------------

Counter = Callable[[str], int]


@dataclass(frozen=True)
class Consumer:
    """`counter(catalogo_id)` cuenta en Python (informacion y comprobacion previa). `sql`, si existe, es una expresion SQL escalar (un conteo) con el parametro `@catalogo_id` que se EVALUA DENTRO
    de la transaccion de retiro de la llave, bajo los controles de la organizacion y del catalogo: solo un consumidor con `sql` queda protegido frente a una publicacion concurrente (que, a su
    vez, debe tomar esos mismos controles). Sin `sql` la comprobacion es previa y deja la ventana de carrera documentada (§63.4)."""

    name: str
    counter: Counter
    sql: str | None = None


_lock = threading.Lock()
_consumers: dict[str, Consumer] = {}


def _valid_sql(sql: str) -> bool:
    text = sql.strip()

    return text.upper().startswith("(SELECT COUNT(") and text.endswith(")") and ";" not in text and "@catalogo_id" in text and "--" not in text and "/*" not in text


def register_consumer(name: str, counter: Counter, sql: str | None = None) -> None:
    """Registra (o reemplaza) un consumidor: `counter(catalogo_id)` devuelve cuantos datos publicados dependen de ese catalogo origen (>= 0). `sql` es opcional (ver `Consumer`): una sola
    expresion `(SELECT COUNT(...) ...)` entre parentesis, sin `;` ni comentarios y que use `@catalogo_id`."""

    if not isinstance(name, str) or not name.strip() or not callable(counter):
        raise ValueError("Un consumidor necesita nombre y una funcion de conteo.")

    if sql is not None and (not isinstance(sql, str) or not _valid_sql(sql)):
        raise ValueError("La expresion SQL del consumidor no es un conteo escalar valido con @catalogo_id.")

    with _lock:
        _consumers[name] = Consumer(name, counter, sql)


def unregister_consumer(name: str) -> None:
    with _lock:
        _consumers.pop(name, None)


def consumers() -> Mapping[str, Consumer]:
    with _lock:
        return MappingProxyType(dict(_consumers))


def consumer_counts(catalog_id: str) -> dict[str, int]:
    """Conteo por consumidor registrado (solo los que tienen dependencias). Falla CERRADO: si un consumidor falla o devuelve algo que no es un entero >= 0, se rechaza con 503
    (REFERENCE_STATE_UNAVAILABLE) y no se modifica nada; nunca se interpreta como "sin uso"."""

    result: dict[str, int] = {}

    for name, consumer in consumers().items():
        try:
            count = consumer.counter(catalog_id)
        except Exception as error:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_STATE_UNAVAILABLE) from error

        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise rk.ReferenceKeyRejection(rk.REFERENCE_STATE_UNAVAILABLE)

        if count:
            result[name] = count

    return result


def consumer_total(catalog_id: str) -> int:
    return sum(consumer_counts(catalog_id).values())


def sql_terms() -> list[str]:
    """Expresiones SQL de los consumidores que protegen la transaccion (en orden estable por nombre)."""

    return [consumer.sql.strip() for _, consumer in sorted(consumers().items()) if consumer.sql]


def python_total(catalog_id: str) -> int:
    """Conteo de los consumidores SIN expresion SQL (los demas ya cuentan dentro de la consulta de referencias entrantes). Falla cerrado como `consumer_counts`."""

    sql_names = {name for name, consumer in consumers().items() if consumer.sql}

    return sum(count for name, count in consumer_counts(catalog_id).items() if name not in sql_names)
