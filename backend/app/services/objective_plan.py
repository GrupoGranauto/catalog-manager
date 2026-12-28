"""CAT-OBJETIVOS (ADR-OBJ-001): modelo PURO de un «Plan de objetivos». Solo biblioteca estandar: sin BigQuery, FastAPI, red ni credenciales, y sin conectar a ninguna ruta.

El catalogo de objetivos «Simple» (`objective_rules`, `objective_integrity`) NO se toca: el plan es una modalidad aparte, con sus tablas (`objective_plan_schema`) y su estado.

Cada operacion recibe el estado y devuelve uno nuevo (o un rechazo `PlanError` con codigo estable y estado HTTP). La persistencia futura debe aplicar el MISMO orden de comprobaciones dentro de
una transaccion: aqui no hay atomicidad real entre procesos.
"""

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

DESTINATION_PROJECT = "base-maestra-gn"            # decision del Owner: destino previsto de los planes
# Propuesto, sin confirmar su compatibilidad ni autorizar su creacion: el destino real sale siempre de la allowlist de la organizacion.
PROPOSED_DATASET = "int_objetivos"
MAX_DIMENSION_LEVELS = 2                           # RF-03
NUMERIC_INTEGER_DIGITS, NUMERIC_SCALE = 29, 9      # capacidad de NUMERIC en BigQuery
DEFAULT_TIMEZONE = "America/Hermosillo"            # decision del Owner: zona por omision del calendario, configurable por plan

INTEGER, DECIMAL, PERCENT, AMOUNT = "entero", "decimal", "porcentaje", "importe"
VALUE_TYPES = (INTEGER, DECIMAL, PERCENT, AMOUNT)

PUBLISHED, VOIDED = "PUBLICADA", "ANULADA"

# RF-17: capacidades por organizacion y plan.
CONFIGURE, CAPTURE, PUBLISH, APPROVE, VOID, CORRECT_CLOSED, VIEW = "configurar", "capturar", "publicar", "aprobar", "anular", "corregir_cerrado", "ver"


class PlanError(Exception):
    def __init__(self, code: str, message: str, status: int = 409, detail: Mapping | None = None):
        super().__init__(message)
        self.code, self.message, self.status, self.detail = code, message, status, dict(detail or {})


def _reject(code: str, message: str, status: int = 409, **detail):
    raise PlanError(code, message, status, detail)


@dataclass(frozen=True)
class Actor:
    """Identidad autenticada (del token, nunca del cuerpo de la peticion) y sus capacidades sobre ESTE plan."""

    user_id: str
    capabilities: frozenset = frozenset()

    def require(self, capability: str) -> None:
        if capability not in self.capabilities:
            _reject("PLAN_FORBIDDEN", "No tienes permiso para esta acción en el plan.", 403, capability=capability)


@dataclass(frozen=True)
class Dimension:
    key: str
    label: str
    catalog_id: str                                # referencia por llave a un catalogo (CAT-LOOKUP)
    label_field_id: str = ""                       # campo de presentacion del origen; sin el no se pueden leer sus llaves


@dataclass(frozen=True)
class Indicator:
    key: str
    label: str
    value_type: str
    minimum: Decimal | None = Decimal(0)
    maximum: Decimal | None = None


@dataclass(frozen=True)
class Block:
    key: str
    label: str
    indicators: tuple[str, ...]


@dataclass(frozen=True)
class Reconciliation:
    """RF-06: la suma de `indicator` en `block` debe igualar la de `against_block`, con tolerancia; fuera de ella exige motivo."""

    indicator: str
    block: str
    against_block: str
    tolerance: Decimal = Decimal(0)


@dataclass(frozen=True)
class Period:
    """RF-05: instantanea del periodo. Se copia en cada publicacion; un cambio de calendario no la reescribe."""

    key: str
    start: date
    end: date
    calendar_version: str


@dataclass(frozen=True)
class Configuration:
    """Configuracion VERSIONADA (RF-03, CA-02): cambiarla crea otra version; lo publicado conserva la suya."""

    version: int
    dimensions: tuple[Dimension, ...]
    indicators: tuple[Indicator, ...]
    blocks: tuple[Block, ...]
    calendar_version: str
    calendar_timezone: str = DEFAULT_TIMEZONE      # zona del calendario de negocio: decide que dia es al cerrar el periodo
    approvers: frozenset = frozenset()             # aprobadores propios del plan; vacio = los de la organizacion
    reconciliations: tuple[Reconciliation, ...] = ()
    variation_warning: Decimal = Decimal("0.5")    # aviso (no bloquea) si el valor cambia mas que esta proporcion
    periods: tuple[Period, ...] = ()               # calendario del plan: las fechas de cierre salen de aqui, nunca de quien publica


@dataclass(frozen=True)
class CellKey:
    period: str
    block: str
    members: tuple[str, ...]                       # llaves de las dimensiones, en su orden
    indicator: str


@dataclass(frozen=True)
class CellVersion:
    key: CellKey
    version: int
    status: str                                    # PUBLICADA o ANULADA
    value: Decimal | None
    batch_id: str
    period: Period
    reason: str = ""
    timezone: str = DEFAULT_TIMEZONE               # zona del calendario al publicar: cambiarla despues no reabre el periodo
    snapshots: tuple[str, ...] = ()                # CL-15: instantanea de cada dimension al publicar (JSON), en el orden de `key.members`
    names: tuple[str, ...] = ()                    # contrato BI (F34): nombre del bloque y del indicador al publicar


@dataclass(frozen=True)
class Draft:
    """RF-07: borrador compartido de un bloque y periodo. Nunca llega al BI."""

    period: str
    block: str
    version: int = 0
    values: tuple[tuple[CellKey, Decimal], ...] = ()
    capturers: frozenset = frozenset()             # TODOS los que capturaron esta version del borrador
    approved_by: str = ""
    approved_digest: str = ""
    correction_reason: str = ""                    # obligatorio para publicar en un periodo cerrado
    approved_after_close: bool = False             # una aprobacion dada con el periodo abierto no autoriza una correccion posterior
    reasons: tuple[tuple[str, str], ...] = ()      # (indicador, motivo del descuadre): se aprueba junto con los valores


@dataclass(frozen=True)
class VoidApproval:
    """Aprobacion de la anulacion de una celda de un periodo cerrado: vale solo para esa version, ese motivo y esa configuracion."""

    key: CellKey
    version: int
    reason: str
    config_version: int
    approved_by: str
    approved_after_close: bool = False


@dataclass(frozen=True)
class ReopenApproval:
    """Aprobacion independiente para reabrir un periodo cerrado: vale solo para ese motivo y esa configuracion."""

    period: str
    reason: str
    config_version: int
    approved_by: str


@dataclass(frozen=True)
class Batch:
    batch_id: str
    idempotency_key: str
    fingerprint: str
    period: str
    block: str
    block_version: int
    published_at: datetime
    published_by: str
    approved_by: str
    cells: int
    capturers: frozenset = frozenset()
    reasons: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Plan:
    plan_id: str
    organization_id: str
    project: str
    dataset: str
    configuration: Configuration
    drafts: Mapping = field(default_factory=dict)      # (periodo, bloque) -> Draft
    cells: tuple[CellVersion, ...] = ()                # bitacora append-only
    batches: tuple[Batch, ...] = ()
    block_versions: Mapping = field(default_factory=dict)  # (periodo, bloque) -> int
    events: tuple[Mapping, ...] = ()                   # RF-15: auditoria con clave, sin valores capturados
    organization_approvers: frozenset = frozenset()    # RF-17: aprobadores por omision de la organizacion
    void_approvals: tuple[VoidApproval, ...] = ()
    closed_periods: frozenset = frozenset()            # periodos que ya estaban cerrados al reconfigurar: solo `reopen_period` los quita
    retired_periods: Mapping = field(default_factory=dict)   # clave -> (Period, zona) de los quitados del calendario: reponerlos despues de su fin no los reabre
    reopen_approvals: tuple[ReopenApproval, ...] = ()
    administrators: frozenset = frozenset()            # ADMIN y SUPER_ADMIN que aprueban sin estar designados (quien actua y quienes ya aprobaron); no se guardan con el plan


def create_plan(plan_id: str, organization_id: str, project: str, dataset: str, allowed: Iterable[tuple[str, str]], configuration: Configuration, actor: Actor,
                organization_approvers: Iterable[str] = ()) -> Plan:
    """RF-02 / CA-03: el destino sale de la allowlist de la organizacion; ademas debe ser el proyecto decidido."""
    actor.require(CONFIGURE)

    if project != DESTINATION_PROJECT or (project, dataset) not in set(allowed):
        _reject("PLAN_DESTINATION_NOT_ALLOWED", "El destino no está autorizado para esta organización.", 400)

    validate_configuration(configuration)
    plan = Plan(plan_id, organization_id, project, dataset, configuration, organization_approvers=frozenset(organization_approvers))
    return _event(plan, "plan_created", actor, version=configuration.version)


def designated_approvers(plan: Plan) -> frozenset:
    """Los del plan si tiene propios; si no, los de la organizacion."""
    return plan.configuration.approvers or plan.organization_approvers


def effective_approvers(plan: Plan) -> frozenset:
    """Quien puede aprobar: los designados mas los administradores (decision del Owner, 28-12). Quien captura sigue sin poder aprobar lo suyo."""
    return designated_approvers(plan) | plan.administrators


def set_organization_approvers(plan: Plan, approvers: Iterable[str], actor: Actor) -> Plan:
    """Cambiar quien aprueba invalida las aprobaciones pendientes: se dieron bajo otra lista."""
    actor.require(CONFIGURE)
    return _event(_without_approvals(replace(plan, organization_approvers=frozenset(approvers))), "plan_approvers_changed", actor)


def _without_approvals(plan: Plan) -> Plan:
    drafts = {key: replace(draft, approved_by="", approved_digest="") for key, draft in plan.drafts.items()}
    return replace(plan, drafts=drafts, void_approvals=(), reopen_approvals=())


def _require_approver(plan: Plan, actor: Actor) -> None:
    actor.require(APPROVE)

    if actor.user_id not in effective_approvers(plan):
        _reject("PLAN_APPROVER_NOT_CONFIGURED", "No estás configurado como aprobador de este plan.", 403)


def business_date(plan: Plan, moment: datetime) -> date:
    """Dia del calendario de negocio en `moment`, que debe traer zona horaria."""
    if moment.tzinfo is None:
        _reject("PLAN_TIME_WITHOUT_ZONE", "La fecha de la operación no indica zona horaria.", 400)

    return moment.astimezone(ZoneInfo(plan.configuration.calendar_timezone)).date()


def _ended(period: Period, zone: str, moment: datetime) -> bool:
    return moment.astimezone(ZoneInfo(zone)).date() > period.end


def is_closed(plan: Plan, period: Period, moment: datetime) -> bool:
    """RF-04: el periodo se cierra solo al terminar su ultimo dia segun el calendario; no hay dias de gracia ni accion manual."""
    return business_date(plan, moment) > period.end


def period_closed(plan: Plan, period: Period, moment: datetime) -> bool:
    """Estado que muestra una lectura: el mismo criterio que aplican las escrituras."""
    return _closed(plan, period, moment)


def _period(plan: Plan, period: Period) -> Period:
    if period not in plan.configuration.periods:
        _reject("PLAN_PERIOD_UNKNOWN", "El periodo no coincide con el calendario del plan.", 400)

    return period


def _closed(plan: Plan, period: Period, moment: datetime) -> bool:
    """Cerrado si lo esta segun el calendario vigente, segun lo ya publicado (fechas y zona de entonces) o porque ya lo estaba al reconfigurar: cambiar el calendario nunca reabre."""
    business_date(plan, moment)                    # rechaza una fecha sin zona aunque el periodo ya este marcado
    published = [cell for cell in plan.cells if cell.key.period == period.key]
    known = [period, *(item for item in plan.configuration.periods if item.key == period.key), *(cell.period for cell in published)]
    return period.key in plan.closed_periods or any(is_closed(plan, item, moment) for item in known) or any(_ended(cell.period, cell.timezone, moment) for cell in published)


def _closed_key(plan: Plan, period: str, moment: datetime) -> bool:
    """Como `_closed`, por clave: la aprobacion no recibe el periodo, sale del calendario del plan o de lo publicado."""
    known = next((item for item in plan.configuration.periods if item.key == period), None) or next((cell.period for cell in plan.cells if cell.key.period == period), None)

    if known is None:
        _reject("PLAN_PERIOD_UNKNOWN", "El periodo no existe en el calendario del plan.", 400)

    return _closed(plan, known, moment)


def _overlap(first: Period, second: Period) -> bool:
    return first.start <= second.end and second.start <= first.end


def validate_configuration(configuration: Configuration) -> None:
    def unique(items, what):
        keys = [item.key for item in items]

        if not keys or len(keys) != len(set(keys)):
            _reject("PLAN_CONFIGURATION_INVALID", f"Se requiere al menos un {what} y sin claves repetidas.", 400)

        return set(keys)

    try:
        ZoneInfo(configuration.calendar_timezone)
    except (ValueError, KeyError, OSError):
        _reject("PLAN_CONFIGURATION_INVALID", "La zona horaria del calendario no es válida.", 400)

    unique(configuration.dimensions, "dimensión")

    if len(configuration.dimensions) > MAX_DIMENSION_LEVELS:
        _reject("PLAN_CONFIGURATION_INVALID", f"Un plan admite hasta {MAX_DIMENSION_LEVELS} niveles de dimensión.", 400)

    if len({item.key for item in configuration.periods}) != len(configuration.periods) or any(item.start > item.end for item in configuration.periods):
        _reject("PLAN_CONFIGURATION_INVALID", "Los periodos no pueden repetirse ni terminar antes de empezar.", 400)

    ordered = sorted(configuration.periods, key=lambda item: item.start)

    if any(_overlap(first, second) for first, second in zip(ordered, ordered[1:])):
        _reject("PLAN_PERIOD_OVERLAP", "Los periodos de un plan no pueden compartir fechas.", 400)

    indicators = unique(configuration.indicators, "indicador")
    blocks = unique(configuration.blocks, "bloque")

    if any(item.value_type not in VALUE_TYPES for item in configuration.indicators):
        _reject("PLAN_CONFIGURATION_INVALID", "Tipo de valor no admitido.", 400)

    by_key = {block.key: set(block.indicators) for block in configuration.blocks}

    if any(not used or not used <= indicators for used in by_key.values()):
        _reject("PLAN_CONFIGURATION_INVALID", "Cada bloque necesita indicadores definidos.", 400)

    if any(item.minimum is not None and item.maximum is not None and item.minimum > item.maximum for item in configuration.indicators):
        _reject("PLAN_CONFIGURATION_INVALID", "El mínimo de un indicador no puede superar su máximo.", 400)

    if configuration.variation_warning < 0 or any(rule.tolerance < 0 for rule in configuration.reconciliations):
        _reject("PLAN_CONFIGURATION_INVALID", "La tolerancia y el aviso de variación no pueden ser negativos.", 400)

    for rule in configuration.reconciliations:
        if not {rule.block, rule.against_block} <= blocks or rule.indicator not in by_key.get(rule.block, set()) & by_key.get(rule.against_block, set()):
            _reject("PLAN_CONFIGURATION_INVALID", "El cuadre debe usar un indicador común a dos bloques definidos.", 400)


def reconfigure(plan: Plan, configuration: Configuration, actor: Actor, now: datetime) -> Plan:
    """RF-03: nueva version. Los borradores abiertos pierden su aprobacion (se valido contra otra configuracion) y los periodos ya cerrados en `now` siguen cerrados con cualquier calendario."""
    actor.require(CONFIGURE)
    validate_configuration(configuration)

    if configuration.version != plan.configuration.version + 1:
        _reject("PLAN_CONFIGURATION_CONFLICT", "La configuración cambió; vuelve a cargarla.")

    # Una clave de bloque o indicador ya usada no vuelve para otra cosa: heredaria sus versiones y borradores.
    used_blocks = {cell.key.block for cell in plan.cells} | {block for _, block in plan.drafts}
    used_indicators = {cell.key.indicator for cell in plan.cells} | {key.indicator for draft in plan.drafts.values() for key, _ in draft.values}

    for items, current_items, used in ((configuration.blocks, plan.configuration.blocks, used_blocks),
                                       (configuration.indicators, plan.configuration.indicators, used_indicators)):
        if {item.key for item in items} & (used - {item.key for item in current_items}):
            _reject("PLAN_CONFIGURATION_INVALID", "No se puede reutilizar la clave de un bloque o indicador que se quitó.", 400)

    business_date(plan, now)
    published = {cell.period for cell in plan.cells}          # lo publicado tambien ocupa sus fechas, aunque ya no este en el calendario

    if any(item.key != old.key and _overlap(item, old) for item in configuration.periods for old in published):
        _reject("PLAN_PERIOD_OVERLAP", "Un periodo nuevo comparte fechas con otro que ya tiene publicaciones.", 400)

    zone = plan.configuration.calendar_timezone
    closed = (plan.closed_periods | {item.key for item in plan.configuration.periods if _closed(plan, item, now)}
              | {key for key, (item, old_zone) in plan.retired_periods.items() if _ended(item, old_zone, now)})
    kept = {item.key for item in configuration.periods}
    retired = {key: value for key, value in {**plan.retired_periods, **{item.key: (item, zone) for item in plan.configuration.periods}}.items() if key not in kept}
    return _event(_without_approvals(replace(plan, configuration=configuration, closed_periods=closed, retired_periods=retired)), "plan_reconfigured", actor, version=configuration.version)


def _reopenable(plan: Plan, period: str, reason: str, now: datetime) -> Period:
    if not reason.strip():
        _reject("PLAN_REASON_REQUIRED", "Indica el motivo de la reapertura.", 400)

    current_period = next((item for item in plan.configuration.periods if item.key == period), None)

    if current_period is None:
        _reject("PLAN_PERIOD_UNKNOWN", "El periodo no existe en el calendario del plan.", 400)

    if any(cell.key.period == period for cell in plan.cells):   # tambien si despues se anulo: hay historial publicado
        _reject("PLAN_PERIOD_PUBLISHED", "El periodo ya tiene publicaciones y no se puede reabrir.")

    if is_closed(plan, current_period, now):
        _reject("PLAN_PERIOD_ENDED", "El periodo ya terminó según el calendario del plan; amplía su fecha antes de reabrirlo.")

    if period not in plan.closed_periods:
        _reject("PLAN_PERIOD_OPEN", "El periodo ya está abierto.")

    return current_period


def _period_capturers(plan: Plan, period: str) -> frozenset:
    return frozenset().union(*(draft.capturers for key, draft in plan.drafts.items() if key[0] == period))


def approve_reopen(plan: Plan, period: str, reason: str, actor: Actor, now: datetime) -> Plan:
    """S12: aprobacion independiente de una reapertura, ligada al motivo y a la configuracion vigente."""
    _require_approver(plan, actor)
    _reopenable(plan, period, reason, now)

    if actor.user_id in _period_capturers(plan, period):
        _reject("PLAN_APPROVER_IS_CAPTURER", "Quien capturó en el periodo no puede aprobar su reapertura.", 403)

    approval = ReopenApproval(period, reason.strip(), plan.configuration.version, actor.user_id)
    others = tuple(item for item in plan.reopen_approvals if item.period != period)
    return _event(replace(plan, reopen_approvals=others + (approval,)), "reopen_approved", actor, period=period, reason=reason.strip())


def reopen_period(plan: Plan, period: str, reason: str, actor: Actor, now: datetime) -> Plan:
    """Reapertura EXPLICITA (decision del Owner, 22-12-2026): solo un periodo sin publicaciones, con el permiso de corregir periodos cerrados y con motivo.

    No fija fechas: el calendario vigente ya debe cubrir `now` (lo amplia quien configura) y el periodo vuelve a cerrarse solo al terminar."""
    actor.require(CORRECT_CLOSED)
    current_period = _reopenable(plan, period, reason, now)
    expected = (period, reason.strip(), plan.configuration.version)
    approval = next((item for item in plan.reopen_approvals if (item.period, item.reason, item.config_version) == expected), None)

    if approval is None or approval.approved_by == actor.user_id or approval.approved_by not in effective_approvers(plan):
        _reject("PLAN_NOT_APPROVED", "Reabrir un periodo necesita la aprobación de otra persona.")

    drafts = {key: replace(draft, approved_by="", approved_digest="", approved_after_close=False) if key[0] == period else draft for key, draft in plan.drafts.items()}
    remaining = tuple(item for item in plan.reopen_approvals if item.period != period)
    return _event(replace(plan, drafts=drafts, closed_periods=plan.closed_periods - {period}, reopen_approvals=remaining), "period_reopened", actor,
                  organization_id=plan.organization_id, period=period, end=current_period.end.isoformat(), reason=reason.strip(),
                  approved_by=approval.approved_by, configuration_version=plan.configuration.version)


def parse_value(indicator: Indicator, raw) -> Decimal:
    try:
        value = Decimal(str(raw).strip())
    except InvalidOperation:
        _reject("PLAN_VALUE_INVALID", f"«{indicator.label}» debe ser un número.", 400, indicator=indicator.key)

    if not value.is_finite() or (indicator.value_type == INTEGER and value != value.to_integral_value()):
        _reject("PLAN_VALUE_INVALID", f"«{indicator.label}» debe ser un número {'entero' if indicator.value_type == INTEGER else 'válido'}.", 400, indicator=indicator.key)

    if not _fits_numeric(value):
        _reject("PLAN_VALUE_INVALID", f"«{indicator.label}» admite hasta {NUMERIC_INTEGER_DIGITS} enteros y {NUMERIC_SCALE} decimales.", 400, indicator=indicator.key)

    if (indicator.minimum is not None and value < indicator.minimum) or (indicator.maximum is not None and value > indicator.maximum):
        _reject("PLAN_VALUE_OUT_OF_RANGE", f"«{indicator.label}» está fuera del rango permitido.", 400, indicator=indicator.key)

    return value


def _fits_numeric(value: Decimal) -> bool:
    """La bitacora guarda NUMERIC: un valor que se redondearia al guardar no coincidiria con lo aprobado."""
    _, digits, exponent = value.as_tuple()
    significant = "".join(map(str, digits)).rstrip("0")

    if not significant:
        return True

    exponent += len(digits) - len(significant)
    return exponent >= -NUMERIC_SCALE and len(significant) + exponent <= NUMERIC_INTEGER_DIGITS


def _still_valid(plan: Plan, draft: Draft, key: CellKey, value: Decimal) -> bool:
    """Un borrador sobrevive a una reconfiguracion: cada celda se revalida contra la configuracion VIGENTE, no solo contra la que habia al guardarla."""
    block = next((item for item in plan.configuration.blocks if item.key == draft.block), None)
    indicator = next((item for item in plan.configuration.indicators if item.key == key.indicator), None)

    if block is None or indicator is None or key.indicator not in block.indicators or len(key.members) != len(plan.configuration.dimensions):
        return False

    try:
        parse_value(indicator, value)
    except PlanError:
        return False

    return True


def save_draft(plan: Plan, period: str, block_key: str, changes: Mapping[CellKey, object], base_version: int, actor: Actor, correction_reason: str | None = None,
               reasons: Mapping[str, str] | None = None, *, now: datetime) -> Plan:
    """RF-07 / CA-09: quien guarda declara la version que leyo; si otra sesion guardo antes, 409. Cualquier cambio invalida la aprobacion (RF-12)."""
    actor.require(CAPTURE)
    if _closed_key(plan, period, now):   # decision del Owner (23-12): en un periodo cerrado, tambien capturar o retirar es corregir
        actor.require(CORRECT_CLOSED)

    block = _block(plan, block_key)
    draft = plan.drafts.get((period, block_key), Draft(period, block_key))

    if base_version != draft.version:
        _reject("PLAN_DRAFT_CONFLICT", "Otra sesión guardó este borrador. Revisa los cambios antes de guardar.", current_version=draft.version)

    indicators = {item.key: item for item in plan.configuration.indicators}
    values = dict(draft.values)

    for key, raw in changes.items():
        if (raw is None or str(raw).strip() == "") and key in values:      # retirar siempre se puede, aunque la configuracion ya no admita la celda
            del values[key]
            continue

        if key.period != period or key.block != block_key or key.indicator not in block.indicators or len(key.members) != len(plan.configuration.dimensions):
            _reject("PLAN_CELL_INVALID", "La celda no pertenece a este bloque y periodo.", 400)

        if raw is None or str(raw).strip() == "":
            values.pop(key, None)
        else:
            values[key] = parse_value(indicators[key.indicator], raw)

    reason = draft.correction_reason if correction_reason is None else correction_reason.strip()
    updated = Draft(period, block_key, draft.version + 1, tuple(sorted(values.items(), key=lambda item: _cell_text(item[0]))), draft.capturers | {actor.user_id},
                    correction_reason=reason,
                    reasons=draft.reasons if reasons is None else tuple(sorted((name, text.strip()) for name, text in reasons.items() if text.strip())))
    return _event(replace(plan, drafts={**plan.drafts, (period, block_key): updated}), "draft_saved", actor, period=period, block=block_key, version=updated.version)


def draft_digest(plan: Plan, draft: Draft) -> str:
    """Huella de lo que se aprueba: configuracion, borrador y versiones publicadas de los bloques de los que depende su cuadre."""
    body = [plan.configuration.version, draft.period, draft.block, draft.version, draft.correction_reason, draft.reasons, [[_cell_text(key), str(value)] for key, value in draft.values],
            sorted(_dependency_versions(plan, draft.period, draft.block).items())]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def approve(plan: Plan, period: str, block_key: str, draft_version: int, actor: Actor, now: datetime, digest: str | None = None) -> Plan:
    """RF-12 / CA-10: aprueba alguien configurado, SIEMPRE distinto de cualquier capturista del borrador (decision del Owner: no se configura), y aprueba una version exacta."""
    _require_approver(plan, actor)
    draft = plan.drafts.get((period, block_key))

    if draft is None or draft.version != draft_version or not draft.values:
        _reject("PLAN_DRAFT_CONFLICT", "El borrador cambió; revisa la versión actual.")

    if actor.user_id in draft.capturers:
        _reject("PLAN_APPROVER_IS_CAPTURER", "Quien captura no puede aprobar el mismo lote.", 403)

    if digest is not None and digest != draft_digest(plan, draft):     # lo revisado incluye configuracion y bloques publicados
        _reject("PLAN_APPROVAL_STALE", "Lo que revisaste cambió; vuelve a cargar el borrador.")

    invalid = [key for key, value in draft.values if not _still_valid(plan, draft, key, value)]

    if invalid:
        _reject("PLAN_CHECKS_FAILED", "El borrador tiene celdas que ya no cumplen la configuración vigente.", 409,
                issues=[{"code": "INVALID_CELL", "blocking": True, "cell": key} for key in invalid])

    approved = replace(draft, approved_by=actor.user_id, approved_digest=draft_digest(plan, draft), approved_after_close=_closed_key(plan, period, now))
    return _event(replace(plan, drafts={**plan.drafts, (period, block_key): approved}), "draft_approved", actor, period=period, block=block_key, version=draft_version)


def pending_approvals(plan: Plan, actor: Actor) -> list[dict]:
    """Borradores sin aprobar que este aprobador puede revisar, con la version y la huella exactas. Sustituye a un aviso de «enviar a aprobacion»."""
    _require_approver(plan, actor)

    return [{"period": draft.period, "block": draft.block, "draft_version": draft.version, "digest": draft_digest(plan, draft), "capturers": sorted(draft.capturers)}
            for _, draft in sorted(plan.drafts.items())
            if draft.values and not draft.approved_by and actor.user_id not in draft.capturers]


def current(plan: Plan, as_of: datetime | None = None) -> dict[CellKey, CellVersion]:
    """RF-11 / RF-13 / CA-06 / CA-11: por llave gana la version MAS ALTA de cualquier estado; si es ANULADA no hay valor. `as_of` reconstruye el estado a esa fecha."""
    published_at = {batch.batch_id: batch.published_at for batch in plan.batches}
    latest: dict[CellKey, CellVersion] = {}

    for cell in plan.cells:
        if as_of is not None and published_at[cell.batch_id] > as_of:
            continue

        if cell.key not in latest or cell.version > latest[cell.key].version:
            latest[cell.key] = cell

    return {key: cell for key, cell in latest.items() if cell.status == PUBLISHED}


def check_publication(plan: Plan, draft: Draft, required: Iterable[CellKey]) -> list[dict]:
    """RF-06, lista «Antes de publicar»: cada punto tiene `blocking`. Celdas que ya no cumplen la configuracion, completitud y cuadre bloquean (el cuadre se desbloquea con motivo); la variacion solo avisa."""
    values, reasons = dict(draft.values), dict(draft.reasons)
    published = current(plan)
    merged = {key: cell.value for key, cell in published.items() if key.period == draft.period}
    merged.update(values)
    issues = [{"code": "MISSING", "blocking": True, "cell": key} for key in required if key not in merged]
    issues += [{"code": "INVALID_CELL", "blocking": True, "cell": key} for key, value in draft.values if not _still_valid(plan, draft, key, value)]

    for rule in plan.configuration.reconciliations:
        if draft.block not in (rule.block, rule.against_block):
            continue

        sides = {name: [value for key, value in merged.items() if key.block == name and key.indicator == rule.indicator]
                 for name in (rule.block, rule.against_block)}

        if not all(sides.values()):               # falta un bloque: no es un cero, no hay comparacion ni motivo que pedir
            issues.append({"code": "RECONCILIATION_PENDING", "blocking": False, "indicator": rule.indicator})
            continue

        difference = sum(sides[rule.block], Decimal(0)) - sum(sides[rule.against_block], Decimal(0))

        if abs(difference) > rule.tolerance:
            issues.append({"code": "RECONCILIATION", "blocking": not str(reasons.get(rule.indicator, "")).strip(), "indicator": rule.indicator, "difference": difference})

    for key, value in values.items():
        previous = published.get(key)

        if previous and previous.value and abs(value - previous.value) / abs(previous.value) > plan.configuration.variation_warning:
            issues.append({"code": "VARIATION", "blocking": False, "cell": key})

    return issues


def publish(plan: Plan, period: Period, block_key: str, idempotency_key: str, required: Iterable[CellKey], actor: Actor,
            now: datetime, snapshot: Callable[[CellKey], tuple[str, ...]] | None = None) -> tuple[Plan, Batch]:
    """RF-08/09/10, CA-04/05/07/08. Todo o nada: o se devuelve el plan con el lote completo, o se lanza y no cambia nada."""
    actor.require(PUBLISH)                        # RF-17: capturar no concede publicar
    draft = plan.drafts.get((period.key, block_key))
    fingerprint = f"{period.key}|{block_key}|{draft.approved_digest if draft else ''}"

    for batch in plan.batches:                    # repetir la misma operacion devuelve el mismo lote, sin filas nuevas
        if batch.idempotency_key == idempotency_key:
            other = draft is not None and draft.values and batch.fingerprint != fingerprint

            if (batch.period, batch.block) != (period.key, block_key) or batch.fingerprint.startswith("void|") or other:
                _reject("PLAN_IDEMPOTENCY_MISMATCH", "La clave ya se usó en otra publicación.")

            return plan, batch

    if draft is None or not draft.approved_by:
        _reject("PLAN_NOT_APPROVED", "El borrador necesita aprobación antes de publicarse.")

    if draft.approved_digest != draft_digest(plan, draft):   # cambio el borrador, la configuracion o un bloque del que depende
        _reject("PLAN_APPROVAL_STALE", "Lo aprobado cambió; se necesita una nueva revisión.")

    if draft.approved_by not in effective_approvers(plan):   # la lista de la organizacion puede cambiar sin pasar por este plan
        _reject("PLAN_APPROVAL_STALE", "Quien aprobó ya no es aprobador; se necesita una nueva revisión.")

    closed = _closed(plan, _period(plan, period), now)

    if closed:
        actor.require(CORRECT_CLOSED)

        if not draft.correction_reason:
            _reject("PLAN_REASON_REQUIRED", "El periodo está cerrado: indica el motivo de la corrección.", 400)

        if not draft.approved_after_close:
            _reject("PLAN_APPROVAL_STALE", "El periodo se cerró después de aprobar: la corrección necesita una nueva aprobación.")

    blocking = [issue for issue in check_publication(plan, draft, required) if issue["blocking"]]

    if blocking:
        _reject("PLAN_CHECKS_FAILED", "Hay puntos pendientes antes de publicar.", 409, issues=blocking)

    published = current(plan)
    highest: dict[CellKey, int] = {}

    for cell in plan.cells:
        highest[cell.key] = max(highest.get(cell.key, 0), cell.version)

    changed = [(key, value) for key, value in draft.values if key not in published or published[key].value != value]

    if not changed:
        _reject("PLAN_NO_CHANGES", "No hay cambios por publicar.")

    batch_id = hashlib.sha256(f"{plan.plan_id}|{idempotency_key}".encode()).hexdigest()[:32]
    block_version = plan.block_versions.get((period.key, block_key), 0) + 1
    batch = Batch(batch_id, idempotency_key, fingerprint, period.key, block_key, block_version, now, actor.user_id, draft.approved_by, len(changed), draft.capturers, draft.reasons)
    reason = draft.correction_reason if closed else ""
    block_name = next((item.label for item in plan.configuration.blocks if item.key == block_key), "")
    indicator_names = {item.key: item.label for item in plan.configuration.indicators}
    cells = tuple(CellVersion(key, highest.get(key, 0) + 1, PUBLISHED, value, batch_id, period, reason, plan.configuration.calendar_timezone,
                              snapshot(key) if snapshot else (),
                              (block_name, indicator_names.get(key.indicator, ""))) for key, value in changed)
    # La version del borrador no vuelve a empezar: una pantalla vieja no puede aprobar ni guardar sobre el siguiente.
    drafts = {**plan.drafts, (period.key, block_key): Draft(period.key, block_key, draft.version)}
    updated = replace(plan, cells=plan.cells + cells, batches=plan.batches + (batch,), drafts=drafts,
                      block_versions={**plan.block_versions, (period.key, block_key): block_version})
    return _event(updated, "batch_published", actor, period=period.key, block=block_key, batch_id=batch_id, cells=len(changed)), batch


def approve_void(plan: Plan, key: CellKey, reason: str, actor: Actor, now: datetime) -> Plan:
    """Aprobacion previa para anular una celda de un periodo cerrado, ligada a la version vigente y al motivo."""
    _require_approver(plan, actor)

    if not reason.strip():
        _reject("PLAN_REASON_REQUIRED", "Indica el motivo de la anulación.", 400)

    cell = current(plan).get(key)

    if cell is None:
        _reject("PLAN_CELL_WITHOUT_VALUE", "La celda no tiene un valor vigente.")

    source = next(batch for batch in plan.batches if batch.batch_id == cell.batch_id)

    if actor.user_id == source.published_by or actor.user_id in source.capturers:
        _reject("PLAN_APPROVER_IS_CAPTURER", "Quien capturó o publicó el valor no puede aprobar su anulación.", 403)

    approval = VoidApproval(key, cell.version, reason.strip(), plan.configuration.version, actor.user_id, _closed(plan, cell.period, now))
    others = tuple(item for item in plan.void_approvals if item.key != key)
    return _event(replace(plan, void_approvals=others + (approval,)), "void_approved", actor, period=key.period, block=key.block)


def void_cell(plan: Plan, key: CellKey, reason: str, idempotency_key: str, actor: Actor, now: datetime) -> Plan:
    """RF-11: anulacion logica como version nueva, con motivo. Nunca reactiva una version anterior."""
    actor.require(VOID)

    fingerprint = f"void|{_cell_text(key)}|{reason.strip()}"

    for batch in plan.batches:
        if batch.idempotency_key == idempotency_key:
            if batch.fingerprint != fingerprint:
                _reject("PLAN_IDEMPOTENCY_MISMATCH", "La clave ya se usó en otra operación.")

            return plan

    if not reason.strip():
        _reject("PLAN_REASON_REQUIRED", "Indica el motivo de la anulación.", 400)

    cell = current(plan).get(key)

    if cell is None:
        _reject("PLAN_CELL_WITHOUT_VALUE", "La celda no tiene un valor vigente.")

    approved_by = ""

    if _closed(plan, cell.period, now):
        actor.require(CORRECT_CLOSED)
        expected = (key, cell.version, reason.strip(), plan.configuration.version)
        match = next((item for item in plan.void_approvals if (item.key, item.version, item.reason, item.config_version) == expected), None)

        if match is None or match.approved_by == actor.user_id or match.approved_by not in effective_approvers(plan) or not match.approved_after_close:
            _reject("PLAN_NOT_APPROVED", "Anular en un periodo cerrado necesita la aprobación de otra persona.")

        approved_by = match.approved_by

    batch_id = hashlib.sha256(f"{plan.plan_id}|{idempotency_key}".encode()).hexdigest()[:32]
    block_version = plan.block_versions.get((key.period, key.block), 0) + 1
    batch = Batch(batch_id, idempotency_key, fingerprint, key.period, key.block, block_version, now, actor.user_id, approved_by, 1)
    voided = CellVersion(key, cell.version + 1, VOIDED, None, batch_id, cell.period, reason.strip(), cell.timezone, cell.snapshots, cell.names)
    updated = replace(plan, cells=plan.cells + (voided,), batches=plan.batches + (batch,), block_versions={**plan.block_versions, (key.period, key.block): block_version},
                      void_approvals=tuple(item for item in plan.void_approvals if item.key != key))
    return _event(updated, "cell_voided", actor, period=key.period, block=key.block, batch_id=batch_id)


def _block(plan: Plan, key: str) -> Block:
    for block in plan.configuration.blocks:
        if block.key == key:
            return block

    _reject("PLAN_BLOCK_UNKNOWN", "El bloque no existe en este plan.", 400)


def _dependency_versions(plan: Plan, period: str, block: str) -> dict[str, int]:
    """RF-10: versiones publicadas de los bloques que participan en los cuadres de `block`, y la propia."""
    names = {block}

    for rule in plan.configuration.reconciliations:
        if block in (rule.block, rule.against_block):
            names |= {rule.block, rule.against_block}

    return {name: plan.block_versions.get((period, name), 0) for name in names}


def _cell_text(key: CellKey) -> str:
    return json.dumps([key.period, key.block, list(key.members), key.indicator], ensure_ascii=False, separators=(",", ":"))


def _event(plan: Plan, action: str, actor: Actor, **detail) -> Plan:
    return replace(plan, events=plan.events + ({"action": action, "actor": actor.user_id, "plan_id": plan.plan_id, **detail},))
