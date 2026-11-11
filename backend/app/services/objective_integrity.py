"""Integridad estructural de un catalogo de OBJETIVOS (modulo PURO: solo biblioteca estandar; no conoce FastAPI, HTTP, BigQuery, transacciones ni rutas).

Regla (decisiones D1 y de campos calculados): un catalogo de objetivos CUMPLE si tiene, entre sus campos,

    >= 1 STRING   normal y activo
    >= 1 DATE     normal y activo
    >= 1 NUMERIC  normal y activo

Un campo CUENTA si y solo si `activo` Y NO `calculado` Y `tipo` es STRING, DATE o NUMERIC. NO cuentan: campos calculados, inactivos, INT64, FLOAT64, BOOL, DATETIME, TIMESTAMP, IMAGEN ni
ningun otro tipo. El nombre, el orden y el identificador de un campo no influyen.

Calculated fields do not satisfy objective catalog minimum-field requirements: un campo calculado no tiene columna fisica (su valor solo existe en la vista `__calc`), no admite captura
manual, no es importable y nunca es DATE; contarlo podria dar por valido un catalogo que no tiene la columna necesaria en la tabla fisica.

Proteccion DINAMICA: ningun campo es "protegido" por si mismo. Una operacion se rechaza solo si dejaria SIN ningun campo contable a un tipo requerido que HOY tiene al menos uno (el
"ultimo" STRING/DATE/NUMERIC). Con dos DATE se puede quitar uno; despues el que queda pasa a ser estructuralmente necesario. Un catalogo todavia incompleto (se configura poco a poco) puede
seguir editandose: una operacion nunca se rechaza por un requisito que YA faltaba, solo por uno que perderia. La validez FINAL (`is_valid`) es lo que decide si se puede crear la tabla fisica.

Este modulo SOLO calcula e informa (resultados estructurados, sin excepciones de negocio ni codigos HTTP): quien lo cablee (Paso C) decide el error estable. No consulta ninguna fuente de datos:
recibe el estado de los campos como argumento, de modo que pueda llamarse dentro de la transaccion con la fila de control de estructura. Nunca muta lo que recibe.

Estado de los campos: una secuencia de `ObjectiveField` o de mapeos con `tipo` y, opcionalmente, `activo` (por omision verdadero), `calculado` (o una formula `calculo` de tipo dict) e identificador
(`campo_id`, `client_id` o `id`); sirve igual para campos persistidos que para borradores de un lote.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

STRING = "STRING"
DATE = "DATE"
NUMERIC = "NUMERIC"

# Tipos requeridos, en el orden en que se informan los faltantes. INT64 NO es un sustituto de NUMERIC.
REQUIRED_TYPES = (STRING, DATE, NUMERIC)

# Motivos estructurados de un resultado de operacion (el Paso C los traduce a errores estables).
REASON_LAST_REQUIRED_FIELD = "last_required_field"      # la operacion dejaria sin ningun campo contable a un tipo requerido que hoy tiene al menos uno
REASON_FIELD_NOT_FOUND = "field_not_found"              # el campo indicado no esta en el estado (no tiene efecto estructural; lo resuelve quien llama)


@dataclass(frozen=True)
class ObjectiveField:
    """Representacion minima de un campo: tipo, si esta activo y si es calculado. `id` es opcional y puede ser un campo_id, un client_id de borrador o cualquier valor hashable."""

    tipo: str
    activo: bool = True
    calculado: bool = False
    id: object = None

    @property
    def normalized_type(self) -> str:
        return _normalize_type(self.tipo)

    @property
    def counts(self) -> bool:
        """True si este campo suma para los requisitos: activo, normal y de tipo STRING, DATE o NUMERIC."""

        return bool(self.activo) and not self.calculado and self.normalized_type in REQUIRED_TYPES

    @property
    def satisfies(self) -> str | None:
        """El tipo requerido que este campo satisface (STRING, DATE o NUMERIC) o None si no cuenta."""

        return self.normalized_type if self.counts else None


def _normalize_type(value) -> str:
    return value.strip().upper() if isinstance(value, str) else ""


def as_objective_field(item) -> ObjectiveField:
    """Adapta un `ObjectiveField` o un mapeo (fila de metadata o borrador) al contrato minimo. No modifica `item`. Un campo es calculado si `calculado` es verdadero o si trae una
    formula (`calculo` dict); `activo` ausente = activo (como el resto del backend)."""

    if isinstance(item, ObjectiveField):
        return item

    if not isinstance(item, Mapping):
        raise TypeError("Un campo debe ser un ObjectiveField o un mapeo con 'tipo'.")

    identifier = next((item[key] for key in ("campo_id", "client_id", "id") if item.get(key) is not None), None)

    return ObjectiveField(
        tipo=item.get("tipo"),
        activo=bool(item.get("activo", True)),
        calculado=bool(item.get("calculado")) or isinstance(item.get("calculo"), dict),
        id=identifier,
    )


def _fields(items: Iterable) -> tuple[ObjectiveField, ...]:
    return tuple(as_objective_field(item) for item in items)


@dataclass(frozen=True)
class ObjectiveRequirementsResult:
    """Estado de los requisitos de un conjunto de campos."""

    counts: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({kind: 0 for kind in REQUIRED_TYPES}))

    @property
    def missing_types(self) -> tuple[str, ...]:
        """Tipos requeridos sin ningun campo contable, en el orden STRING, DATE, NUMERIC."""

        return tuple(kind for kind in REQUIRED_TYPES if self.counts.get(kind, 0) < 1)

    @property
    def is_valid(self) -> bool:
        return not self.missing_types


@dataclass(frozen=True)
class ObjectiveOperationResult:
    """Resultado de simular una operacion sobre el estado actual.

    `allowed`: la operacion no deja sin campos contables a un tipo requerido que hoy tiene alguno. `requirements`: requisitos del estado RESULTANTE. `required_type`: el tipo que se
    perderia (el primero, en el orden STRING, DATE, NUMERIC) cuando se rechaza. `reason`: motivo estructurado (None si se permite). `lost_types`: todos los tipos que se perderian."""

    allowed: bool
    requirements: ObjectiveRequirementsResult
    required_type: str | None = None
    reason: str | None = None
    lost_types: tuple[str, ...] = ()

    @property
    def missing_types(self) -> tuple[str, ...]:
        """Tipos requeridos que faltan en el estado resultante (incluye los que ya faltaban antes)."""

        return self.requirements.missing_types

    @property
    def is_valid_after(self) -> bool:
        return self.requirements.is_valid


# --- evaluacion ------------------------------------------------------------------------------------------------------------------------------

def _evaluate(fields: tuple[ObjectiveField, ...]) -> ObjectiveRequirementsResult:
    counts = {kind: 0 for kind in REQUIRED_TYPES}

    for item in fields:
        kind = item.satisfies

        if kind is not None:
            counts[kind] += 1

    return ObjectiveRequirementsResult(counts=MappingProxyType(counts))


def evaluate_objective_requirements(fields: Iterable) -> ObjectiveRequirementsResult:
    """Conteo por tipo requerido, tipos faltantes y validez de un conjunto de campos. Un conjunto vacio no cumple (faltan los tres)."""

    return _evaluate(_fields(fields))


def evaluate_batch(current_fields: Iterable, new_fields: Iterable) -> ObjectiveRequirementsResult:
    """Cumplimiento FINAL de los campos actuales mas los borradores nuevos (un lote solo agrega). Soporta un catalogo vacio. `is_valid` falso = el estado final no cumple."""

    return _evaluate(_fields(current_fields) + _fields(new_fields))


# --- simulacion de operaciones ----------------------------------------------------------------------------------------------------------

def _decide(before: tuple[ObjectiveField, ...], after: tuple[ObjectiveField, ...]) -> ObjectiveOperationResult:
    previous = _evaluate(before)
    result = _evaluate(after)
    lost = tuple(kind for kind in REQUIRED_TYPES if previous.counts[kind] >= 1 and result.counts[kind] < 1)

    if lost:
        return ObjectiveOperationResult(False, result, required_type=lost[0], reason=REASON_LAST_REQUIRED_FIELD, lost_types=lost)

    return ObjectiveOperationResult(True, result)


def _index_of(fields: tuple[ObjectiveField, ...], field_id) -> int | None:
    if field_id is None:
        return None

    return next((position for position, item in enumerate(fields) if item.id == field_id), None)


def _not_found(fields: tuple[ObjectiveField, ...]) -> ObjectiveOperationResult:
    return ObjectiveOperationResult(True, _evaluate(fields), reason=REASON_FIELD_NOT_FOUND)


def check_field_removal(fields: Iterable, field_id) -> ObjectiveOperationResult:
    """Eliminar (o desactivar) el campo `field_id`: se permite salvo que sea el ultimo campo contable de un tipo requerido."""

    state = _fields(fields)
    position = _index_of(state, field_id)

    if position is None:
        return _not_found(state)

    return _decide(state, state[:position] + state[position + 1:])


def check_type_change(fields: Iterable, field_id, new_type, new_calculated: bool | None = None) -> ObjectiveOperationResult:
    """Cambiar el tipo del campo `field_id` a `new_type` (el tipo anterior sale del propio estado). `new_calculated`: None = no cambia la modalidad; True/False = el campo pasa a calculado /
    normal (hoy el sistema NO permite esa conversion; se cubre aqui como defensa, no porque exista el flujo). Un campo inactivo no cuenta antes ni despues."""

    state = _fields(fields)
    position = _index_of(state, field_id)

    if position is None:
        return _not_found(state)

    current = state[position]
    changed = ObjectiveField(
        tipo=new_type,
        activo=current.activo,
        calculado=current.calculado if new_calculated is None else bool(new_calculated),
        id=current.id,
    )

    return _decide(state, state[:position] + (changed,) + state[position + 1:])


def check_active_change(fields: Iterable, field_id, active: bool) -> ObjectiveOperationResult:
    """Activar o desactivar el campo `field_id` sin eliminarlo del estado: desactivar el ultimo contable de un tipo requerido se rechaza; activar uno que repara un requisito se permite."""

    state = _fields(fields)
    position = _index_of(state, field_id)

    if position is None:
        return _not_found(state)

    current = state[position]
    changed = ObjectiveField(tipo=current.tipo, activo=bool(active), calculado=current.calculado, id=current.id)

    return _decide(state, state[:position] + (changed,) + state[position + 1:])


# --- proteccion dinamica ------------------------------------------------------------------------------------------------------------------

def protected_fields(fields: Iterable) -> dict:
    """Campos que HOY son el unico contable de su tipo requerido: `{id: tipo_requerido}`. Es una condicion DERIVADA del estado (no una bandera del campo): con dos DATE ninguno aparece;
    al quedar uno, aparece. Los campos sin identificador no se incluyen (no se pueden senalar)."""

    state = _fields(fields)
    counting = {kind: [item for item in state if item.satisfies == kind] for kind in REQUIRED_TYPES}

    return {items[0].id: kind for kind, items in counting.items() if len(items) == 1 and items[0].id is not None}
