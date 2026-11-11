"""Invariantes y operaciones de VERSIONES por vigencia (Paso H-A de "Historico por vigencia para catalogos"). Modulo PURO: solo biblioteca estandar; no conoce FastAPI, HTTP, BigQuery,
transacciones ni rutas. Recibe el estado (las versiones de UNA entidad) y la fecha de hoy como argumentos y devuelve resultados estructurados: quien lo cablee (H-B) los traduce a errores
estables y ejecuta el plan DENTRO de una transaccion (ver docs/catalog-vigencia.md).

Modelo (H1-H12): SCD tipo 2 en la misma tabla fisica; cada fila es una version. Columnas tecnicas reservadas con prefijo `_`: `_entidad_id`, `_version`, `_vigencia_desde`, `_vigencia_hasta`.

Vigencia (H2): DATE, `desde` INCLUSIVE y `hasta` EXCLUSIVE (rango semiabierto); `hasta = None` = version abierta. Una version esta EN VIGOR en la fecha f si `desde <= f` y (`hasta is None` o `f < hasta`).
Traduccion con la "fecha de baja" visible de negocio (INCLUSIVE, el ultimo dia en vigor): `hasta = fecha_baja + 1 dia` y `fecha_baja = hasta - 1 dia` (`hasta_from_baja`, `baja_from_hasta`).
Ejemplo: baja visible 14-mar -> `hasta = 15-mar`; la version siguiente empieza el 15-mar: sin solapamientos ni huecos accidentales.

Invariantes de UNA entidad (`validate_versions`):
  * todas las versiones son de la misma entidad y su numero de version es unico y consecutivo (1..n) en el orden temporal;
  * cada rango es valido: `desde < hasta` (nunca vacio ni invertido);
  * no hay solapamientos;
  * a lo mas UNA version abierta, y si existe es la ultima (una baja la cierra: 0 abiertas es valido);
  * se permiten HUECOS entre versiones (baja y reingreso).

Operaciones: alta, cambio efectivo (nueva vigencia), baja, reingreso y clasificacion correccion-vs-cambio. Retroactividad v1 (H5): el cambio efectivo SOLO parte la version ABIERTA y exige
`fecha_efectiva > desde` de esa version; no se inserta una version dentro de historia ya cerrada. Ningun plan muta lo recibido.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

# --- columnas tecnicas reservadas (H11) ---------------------------------------------------------------------------------------------------------------------
COL_ENTITY = "_entidad_id"
COL_VERSION = "_version"
COL_FROM = "_vigencia_desde"
COL_TO = "_vigencia_hasta"
TECHNICAL_COLUMNS = (COL_ENTITY, COL_VERSION, COL_FROM, COL_TO)
_TECHNICAL_UPPER = frozenset(name.upper() for name in TECHNICAL_COLUMNS)

TIMEZONE = "America/Hermosillo"          # sin horario de verano: una fecha de negocio es un DATE de esta zona

# --- motivos estructurados ----------------------------------------------------------------------------------------------------------------------------------
PROBLEM_MIXED_ENTITY = "mixed_entity"
PROBLEM_VERSION_SEQUENCE = "version_sequence"
PROBLEM_EMPTY_RANGE = "empty_range"
PROBLEM_OVERLAP = "overlap"
PROBLEM_MULTIPLE_OPEN = "multiple_open"
PROBLEM_OPEN_NOT_LAST = "open_not_last"

REJECT_STALE_VERSION = "stale_version"                    # expected_version != version abierta actual (otro usuario ya cambio la entidad)
REJECT_NO_OPEN_VERSION = "no_open_version"                # la entidad esta dada de baja: usar reingreso
REJECT_ALREADY_OPEN = "already_open"                      # reingreso de una entidad que ya esta vigente
REJECT_EFFECTIVE_NOT_AFTER_START = "effective_not_after_start"      # fecha efectiva <= inicio de la version abierta
REJECT_HISTORY_INSERT_NOT_SUPPORTED = "history_insert_not_supported"  # v1: no se inserta en historia cerrada
REJECT_BAJA_BEFORE_START = "baja_before_start"            # fecha de baja anterior al inicio de la version abierta
REJECT_REACTIVATION_OVERLAPS = "reactivation_overlaps"    # el reingreso empieza antes del fin de la ultima version
REJECT_FUTURE_TOO_FAR = "future_too_far"
REJECT_NO_CHANGES = "no_changes"
REJECT_BUSINESS_KEY_EMPTY = "business_key_empty"
REJECT_ENTITY_EXISTS = "entity_exists"
REJECT_EMPTY_ENTITY = "empty_entity"

EDIT_CORRECTION = "correction"            # solo campos NO versionados: se corrige en sitio, sin nueva version
EDIT_VERSIONED_CHANGE = "versioned_change"  # algun campo versionado: exige cambio efectivo (nueva vigencia) o correccion explicita

# Textos que el SQL de H-B pondra en `ASSERT ... AS '<texto>'` y que `classify_engine_error` reconoce (validados en el spike de DEV).
ASSERT_CONFLICT = "VIGENCIA_CONFLICT"
ASSERT_OPEN_COUNT = "OPEN_COUNT"
ASSERT_EMPTY_RANGE = "EMPTY_RANGE"
ASSERT_OVERLAP = "OVERLAP"
ASSERT_ENTITY_EXISTS = "ENTITY_EXISTS"          # alta: ya hay una entidad con la misma clave de negocio
ASSERT_VERSION_DUPLICATE = "VERSION_DUPLICATE"  # reingreso: otra operacion ya creo esa version
ASSERT_NAMES = (ASSERT_CONFLICT, ASSERT_OPEN_COUNT, ASSERT_EMPTY_RANGE, ASSERT_OVERLAP, ASSERT_ENTITY_EXISTS, ASSERT_VERSION_DUPLICATE)
ENGINE_CONFLICT = "conflict"              # la operacion perdio una carrera o rompe un invariante: NO se reintenta
ENGINE_SERIALIZATION = "serialization"    # conflicto de DML concurrente del motor: SE reintenta con espera
ENGINE_OTHER = "other"

_FAR = date.max


@dataclass(frozen=True)
class Version:
    entidad_id: str
    version: int
    desde: date
    hasta: date | None = None
    registro_id: str | None = None

    @property
    def is_open(self) -> bool:
        return self.hasta is None


@dataclass(frozen=True)
class Problem:
    code: str
    detail: str = ""
    versions: tuple = ()


@dataclass(frozen=True)
class Rejection:
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class Plan:
    """Lo que H-B ejecutara dentro de UNA transaccion: cerrar `close` (hasta nuevo) y/o insertar `insert`. `expected_version` es la condicion del UPDATE (concurrencia optimista)."""

    kind: str
    entidad_id: str
    expected_version: int | None
    close_version: int | None = None
    close_hasta: date | None = None
    insert: Version | None = None


# --- traduccion fecha de baja <-> hasta -------------------------------------------------------------------------------------------------------------------------
def hasta_from_baja(fecha_baja: date) -> date:
    """Fecha de baja visible (INCLUSIVE, ultimo dia en vigor) -> `_vigencia_hasta` (EXCLUSIVE)."""

    return fecha_baja + timedelta(days=1)


def baja_from_hasta(hasta: date | None) -> date | None:
    """`_vigencia_hasta` (EXCLUSIVE) -> fecha de baja visible (INCLUSIVE). `None` (abierta) -> `None`."""

    return None if hasta is None else hasta - timedelta(days=1)


# --- columnas tecnicas ------------------------------------------------------------------------------------------------------------------------------------------
def is_technical_column(name) -> bool:
    return isinstance(name, str) and name.upper() in _TECHNICAL_UPPER


# --- consultas de vigencia --------------------------------------------------------------------------------------------------------------------------------------
def in_force(version: Version, on: date) -> bool:
    """Semantica EXACTA del join de BI: `on >= desde AND (on < hasta OR hasta IS NULL)`."""

    return version.desde <= on and (version.hasta is None or on < version.hasta)


def version_on(versions: Iterable[Version], on: date) -> Version | None:
    """La version en vigor en una fecha (con invariantes validos hay a lo mas una)."""

    found = [v for v in versions if in_force(v, on)]

    return found[0] if len(found) == 1 else None


def open_version(versions: Iterable[Version]) -> Version | None:
    opened = [v for v in versions if v.is_open]

    return opened[0] if len(opened) == 1 else None


def _ordered(versions: Iterable[Version]) -> list[Version]:
    return sorted(versions, key=lambda v: (v.version, v.desde))


# --- invariantes ------------------------------------------------------------------------------------------------------------------------------------------------
def validate_versions(versions: Iterable[Version]) -> list[Problem]:
    """Lista de problemas de integridad de las versiones de UNA entidad (vacia = valida). Pura y sin excepciones."""

    items = _ordered(versions)
    problems: list[Problem] = []

    if not items:
        return problems

    if len({v.entidad_id for v in items}) > 1:
        problems.append(Problem(PROBLEM_MIXED_ENTITY, "las versiones pertenecen a mas de una entidad"))

    if [v.version for v in items] != list(range(1, len(items) + 1)):
        problems.append(Problem(PROBLEM_VERSION_SEQUENCE, "el numero de version debe ser unico y consecutivo desde 1", tuple(v.version for v in items)))

    for v in items:
        if v.hasta is not None and v.desde >= v.hasta:
            problems.append(Problem(PROBLEM_EMPTY_RANGE, "desde debe ser menor que hasta", (v.version,)))

    for index, first in enumerate(items):
        for second in items[index + 1:]:
            if first.desde < (second.hasta or _FAR) and second.desde < (first.hasta or _FAR):
                problems.append(Problem(PROBLEM_OVERLAP, "rangos solapados", (first.version, second.version)))

    opened = [v for v in items if v.is_open]

    if len(opened) > 1:
        problems.append(Problem(PROBLEM_MULTIPLE_OPEN, "mas de una version abierta", tuple(v.version for v in opened)))

    if opened and items[-1] is not opened[-1]:
        problems.append(Problem(PROBLEM_OPEN_NOT_LAST, "la version abierta debe ser la ultima", (opened[-1].version,)))

    return problems


# --- operaciones ------------------------------------------------------------------------------------------------------------------------------------------------
def plan_create(entidad_id: str, fecha_inicio: date) -> Plan:
    """Alta de una entidad nueva: version 1 abierta desde `fecha_inicio`."""

    return Plan("create", entidad_id, None, insert=Version(entidad_id, 1, fecha_inicio, None))


def plan_change(versions: Sequence[Version], effective: date, expected_version: int, today: date | None = None, max_future_days: int | None = None) -> Plan | Rejection:
    """Cambio efectivo (nueva vigencia) sobre la version ABIERTA (H5): cierra la abierta en `effective` e inserta la version siguiente desde `effective`. `effective` puede ser hoy, futuro o
    pasado controlado, siempre que sea > `desde` de la abierta. Insertar dentro de historia cerrada no esta soportado en v1."""

    items = _ordered(versions)

    if not items:
        return Rejection(REJECT_EMPTY_ENTITY, "la entidad no tiene versiones")

    current = open_version(items)

    if current is None:
        return Rejection(REJECT_NO_OPEN_VERSION, "la entidad esta dada de baja: use el reingreso")

    if expected_version != current.version:
        return Rejection(REJECT_STALE_VERSION, "otra operacion cambio la entidad: recargue antes de continuar")

    if effective <= current.desde:
        closed_ranges = [v for v in items if v is not current and v.desde <= effective < (v.hasta or _FAR)]

        if closed_ranges:
            return Rejection(REJECT_HISTORY_INSERT_NOT_SUPPORTED, "insertar una version dentro de historia cerrada no esta soportado")

        return Rejection(REJECT_EFFECTIVE_NOT_AFTER_START, "la fecha efectiva debe ser posterior al inicio de la version vigente")

    if max_future_days is not None and today is not None and effective > today + timedelta(days=max_future_days):
        return Rejection(REJECT_FUTURE_TOO_FAR, "la fecha efectiva esta demasiado lejos en el futuro")

    return Plan("change", current.entidad_id, current.version, current.version, effective, Version(current.entidad_id, current.version + 1, effective, None))


def plan_close(versions: Sequence[Version], fecha_baja: date, expected_version: int) -> Plan | Rejection:
    """Baja: cierra la version abierta. `fecha_baja` es el ULTIMO dia en vigor (inclusive); se guarda `hasta = fecha_baja + 1`. No hay DELETE fisico."""

    items = _ordered(versions)

    if not items:
        return Rejection(REJECT_EMPTY_ENTITY, "la entidad no tiene versiones")

    current = open_version(items)

    if current is None:
        return Rejection(REJECT_NO_OPEN_VERSION, "la entidad ya esta dada de baja")

    if expected_version != current.version:
        return Rejection(REJECT_STALE_VERSION, "otra operacion cambio la entidad: recargue antes de continuar")

    hasta = hasta_from_baja(fecha_baja)

    if hasta <= current.desde:
        return Rejection(REJECT_BAJA_BEFORE_START, "la fecha de baja no puede ser anterior al inicio de la version vigente")

    return Plan("close", current.entidad_id, current.version, current.version, hasta)


def plan_reactivate(versions: Sequence[Version], fecha_inicio: date) -> Plan | Rejection:
    """Reingreso: nueva version (misma entidad) desde `fecha_inicio` >= fin de la ultima version. Deja un hueco si `fecha_inicio` es posterior a ese fin."""

    items = _ordered(versions)

    if not items:
        return Rejection(REJECT_EMPTY_ENTITY, "la entidad no tiene versiones")

    if open_version(items) is not None:
        return Rejection(REJECT_ALREADY_OPEN, "la entidad ya esta vigente")

    last = items[-1]

    if last.hasta is not None and fecha_inicio < last.hasta:
        return Rejection(REJECT_REACTIVATION_OVERLAPS, "el reingreso no puede empezar antes del fin de la version anterior")

    return Plan("reactivate", last.entidad_id, last.version, insert=Version(last.entidad_id, last.version + 1, fecha_inicio, None))


def classify_edit(changed_fields: Iterable[str], versioned_fields: Iterable[str]) -> str:
    """Correccion en sitio (solo campos NO versionados) o cambio versionado (exige nueva vigencia o una correccion explicita). Los nombres se comparan sin distinguir mayusculas."""

    versioned = {name.upper() for name in versioned_fields}

    return EDIT_VERSIONED_CHANGE if any(name.upper() in versioned for name in changed_fields) else EDIT_CORRECTION


def changed_fields(current: Mapping, incoming: Mapping) -> list[str]:
    """Campos del `incoming` cuyo valor difiere del vigente (para decidir correccion vs cambio). Un campo ausente en `incoming` no cuenta como cambio."""

    return [name for name, value in incoming.items() if current.get(name) != value]


def business_key(values: Mapping, key_fields: Sequence[str]) -> tuple | Rejection:
    """Clave de negocio (uno o VARIOS campos) normalizada: textos recortados, ninguna parte vacia. Nunca el nombre como identidad: los campos de la clave los configura el catalogo."""

    if not key_fields:
        return Rejection(REJECT_BUSINESS_KEY_EMPTY, "el catalogo no tiene clave de negocio")

    parts = []

    for name in key_fields:
        value = values.get(name)
        value = value.strip() if isinstance(value, str) else value

        if value is None or value == "":
            return Rejection(REJECT_BUSINESS_KEY_EMPTY, f"la clave de negocio '{name}' no puede estar vacia")

        parts.append(value)

    return tuple(parts)


def classify_engine_error(message: str) -> str:
    """Clasifica el mensaje de un error de BigQuery de una operacion de versiones: conflicto de negocio (carrera perdida o invariante roto; NO se reintenta), conflicto de serializacion del motor
    (SE reintenta con espera) u otro. Reconoce los textos de `ASSERT ... AS` y el mensaje de serializacion observados en el spike de DEV."""

    text = (message or "").lower()

    if any(token.lower() in text for token in ASSERT_NAMES):
        return ENGINE_CONFLICT

    if "could not serialize access" in text or "concurrent update" in text or "serializ" in text:
        return ENGINE_SERIALIZATION

    return ENGINE_OTHER


def assert_name(message: str) -> str | None:
    """Nombre del `ASSERT ... AS '<nombre>'` que fallo (o None). El servicio lo traduce a un codigo estable."""

    text = message or ""

    return next((name for name in ASSERT_NAMES if name in text), None)


@dataclass
class EntityHistory:
    """Conveniencia de lectura: versiones ordenadas de una entidad y su validacion."""

    versions: list[Version] = field(default_factory=list)

    def problems(self) -> list[Problem]:
        return validate_versions(self.versions)

    def on(self, day: date) -> Version | None:
        return version_on(self.versions, day)
