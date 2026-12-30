"""CAT-OBJETIVOS (RF-15, RF-17, S12): orquestacion de los planes. Autoriza, valida el destino, aplica el modelo puro y persiste con reintento; las reglas viven en `objective_plan`.

Con OBJECTIVE_PLANS_ENABLED apagado todo responde 404 y no se consulta nada. Un plan de una organizacion donde el usuario no tiene rol responde igual que uno inexistente.
"""

import itertools
import unicodedata
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import HTTPException
from google.api_core.exceptions import GoogleAPICallError

from app.config import settings
from app.environments import EnvironmentViolation, is_plan_destination
from app.services import objective_plan as op
from app.services import objective_plan_access as access
from app.services import objective_plan_calendar as calendar
from app.services import objective_plan_codec as codec
from app.services import objective_plan_members
from app.services import objective_plan_repository as repository
from app.services import reference_dimensions
from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.catalog_service import catalog_service
from app.utils.authorization import Permission, can, role_for
from app.utils.cache import TTLCache
from app.utils.parallel import gather

MAX_ATTEMPTS = 4
MAX_REQUIRED_CELLS = 5000


def fail(status: int, code: str, message: str, **detail) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **detail})


def _frozen_names(cell: op.CellVersion) -> dict:
    """Nombres congelados al publicar (puntos, bloque e indicador). Una instantanea ilegible deja el nombre vacio: la lectura no falla."""

    members = []

    for text in cell.snapshots:
        try:
            members.append(reference_dimensions.from_json(text).presentacion)
        except reference_dimensions.SnapshotRejected:
            members.append(None)

    names = cell.names or (None, None)
    return {"member_labels": members, "block_label": names[0], "indicator_label": names[1]}


def _public(value):
    if isinstance(value, op.CellKey):
        return codec.key_to(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _public(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_public(item) for item in value]
    return value


def clean_name(name: str) -> tuple[str, str]:
    """(nombre a mostrar, clave de unicidad): NFKC, espacios colapsados y sin distinguir mayusculas. Los acentos si distinguen."""

    shown = " ".join(unicodedata.normalize("NFKC", name).split())

    return shown, shown.casefold()


def _approvers_used(before: op.Plan, after: op.Plan) -> frozenset:
    """Aprobadores en los que se apoya la escritura: deben seguir teniendo acceso al confirmarla."""

    used = {batch.approved_by for batch in after.batches[len(before.batches):]}
    used |= {event.get("approved_by") for event in after.events[len(before.events):]}

    return frozenset(item for item in used if item)


class ObjectivePlanService:
    def __init__(self, repo=repository, members=objective_plan_members.lookup_members, clock=lambda: datetime.now(timezone.utc)):
        self._repo, self._members, self._now = repo, members, clock
        self._organizations = TTLCache(default_ttl=600)          # plan -> organizacion: un plan no cambia de organizacion

    # --- autorizacion ----------------------------------------------------------------------------------------------------------

    @staticmethod
    def _require_enabled() -> None:
        if not settings.objective_plans_enabled:
            raise fail(404, "OBJECTIVE_PLANS_DISABLED", "Los planes de objetivos no están habilitados.")

    def _role(self, user: dict, organization_id: str) -> str:
        role = role_for(user, organization_id)

        if role is None:
            raise fail(404, "PLAN_NOT_FOUND", "Plan no encontrado.")

        return role

    def _configurer(self, user: dict, organization_id: str) -> None:
        self._require_enabled()

        if not can(self._role(user, organization_id), Permission.MANAGE_CATALOG):
            self._rejected(user, organization_id, None, "PLAN_FORBIDDEN")
            raise fail(403, "PLAN_FORBIDDEN", "No tienes permiso para configurar planes en esta organización.")

    def organization_of(self, plan_id: str) -> str:
        """Organizacion REAL del plan, resuelta en el servidor, para la autorizacion central de la ruta (A-17)."""

        self._require_enabled()
        hit, organization_id = self._organizations.get(plan_id)

        if hit:
            return organization_id

        header = self._repo.header(plan_id)

        if header is None:
            raise fail(404, "PLAN_NOT_FOUND", "Plan no encontrado.")

        self._organizations.set(plan_id, header["organizacion_id"])

        return header["organizacion_id"]

    def _context(self, user: dict, plan_id: str):
        organization_id = self.organization_of(plan_id)
        role = self._role(user, organization_id)
        # Dos tandas: el control se lee ANTES de aprobadores y concesiones; dentro de cada tanda las lecturas no dependen entre si.
        header, control = gather(lambda: self._repo.header(plan_id), lambda: self._repo.control_revision(organization_id))

        if header is None:
            raise fail(404, "PLAN_NOT_FOUND", "Plan no encontrado.")

        header = {**header, "control": control}
        plan, granted = gather(lambda: self._repo.load(header), lambda: self._repo.grants(organization_id, plan_id, str(user["usuario_id"])))
        plan = replace(plan, administrators=self._administrators(plan, str(user["usuario_id"]), can(role, Permission.MANAGE_CATALOG)))
        actor = op.Actor(str(user["usuario_id"]), access.capabilities(user, organization_id, granted, op.effective_approvers(plan)))

        return header, plan, actor

    def _administrators(self, plan: op.Plan, user_id: str, is_admin: bool) -> frozenset:
        """Administradores que cuentan como aprobadores: quien actua, por su rol, y quienes ya aprobaron sin estar designados (se consulta solo en ese caso)."""

        approvals = [*plan.drafts.values(), *plan.void_approvals, *plan.reopen_approvals]
        pending = {item.approved_by for item in approvals if item.approved_by} - op.designated_approvers(plan) - {user_id}
        found = {item for item in pending if (self._repo.member(plan.organization_id, item) or {}).get("admin")}

        return frozenset(found | ({user_id} if is_admin else set()))

    def _rejected(self, user: dict, organization_id: str, plan_id: str | None, code: str) -> None:
        audit_service.event(user, AuditAction.OBJECTIVE_PLAN_REJECTED, outcome=Outcome.REJECTED, organization_id=organization_id, resource_type="objective_plan",
                            resource_id=plan_id, metadata={"codigo": code})

    def _audit(self, user: dict, action: AuditAction, organization_id: str, plan_id: str | None, **metadata) -> None:
        audit_service.event(user, action, organization_id=organization_id, resource_type="objective_plan", resource_id=plan_id, metadata=metadata)

    def _http(self, error: op.PlanError, user: dict, organization_id: str, plan_id: str | None) -> HTTPException:
        if error.status == 403:
            self._rejected(user, organization_id, plan_id, error.code)

        return fail(error.status, error.code, error.message, **_public(error.detail))

    def _no_self_grant(self, user: dict, organization_id: str, plan_id: str | None, before: frozenset, after: frozenset) -> None:
        """S12: nadie se concede facultades a si mismo; otro administrador de la organizacion tiene que hacerlo. Y solo se designa a quien tiene acceso a ella."""

        added = after - before

        if str(user["usuario_id"]) in added:
            raise op.PlanError("PLAN_SELF_GRANT", "Otro administrador debe concederte ese permiso.", 403)

        if any(self._repo.member(organization_id, item) is None for item in added):
            raise op.PlanError("PLAN_PERMISSION_INVALID", "El usuario no tiene acceso activo a la organización.", 400)

    def _approval_guard(self, plan: op.Plan, updated: op.Plan) -> dict:
        used = {approver: self._repo.member(plan.organization_id, approver) for approver in _approvers_used(plan, updated)}

        if any(found is None for found in used.values()):
            raise op.PlanError("PLAN_APPROVAL_STALE", "Quien aprobó ya no tiene acceso; se necesita una nueva revisión.")

        return {approver: found["super_admin"] for approver, found in used.items()}

    def _publisher_guard(self, plan: op.Plan, updated: op.Plan) -> dict | None:
        """S12: solo cuando la escritura confirma un lote (publicar o anular). Las concesiones exigidas son las que la operacion uso."""

        added = updated.batches[len(plan.batches):]

        if not added:
            return None

        user_id = added[0].published_by
        found = self._repo.member(plan.organization_id, user_id)

        if found is None:
            raise op.PlanError(repository.PUBLISHER_REVOKED, "Ya no tienes permiso para publicar en este plan.", 403)

        written = updated.cells[len(plan.cells):]
        # Anular y corregir un periodo cerrado (motivo) son de quien administra; capturar, de quien sigue agregado.
        admin = found["admin"]

        if not admin and any(cell.status == op.VOIDED or cell.reason for cell in written):
            raise op.PlanError(repository.PUBLISHER_REVOKED, "Ya no tienes permiso para publicar en este plan.", 403)

        return {"usuario_id": user_id, "super_admin": found["super_admin"], "admin": admin}

    def _mutate(self, user: dict, plan_id: str, operation, action: AuditAction, **metadata):
        """Lee, decide y escribe; si otra escritura entro antes, vuelve a empezar para decidir con el estado nuevo."""

        for _ in range(MAX_ATTEMPTS):
            try:
                header, plan, actor = self._context(user, plan_id)
            except op.PlanError as error:
                raise fail(error.status, error.code, error.message) from None

            try:
                if not is_plan_destination(settings, plan.project, plan.dataset):
                    raise op.PlanError("PLAN_DESTINATION_NOT_ALLOWED", "El destino del plan no está autorizado en este entorno.", 400)

                updated, result = operation(plan, actor)
                self._repo.save(plan, updated, header["revision"], actor.user_id, header["control"], self._approval_guard(plan, updated),
                                self._publisher_guard(plan, updated))
            except repository.ConcurrentUpdate:
                continue
            except op.PlanError as error:
                raise self._http(error, user, header["organizacion_id"], plan_id) from None

            if updated != plan:
                self._audit(user, action, header["organizacion_id"], plan_id, **metadata)

            return updated, result

        raise fail(409, "PLAN_CONCURRENT_UPDATE", "Hay otros cambios en curso en este plan. Vuelve a intentarlo.")

    # --- dimensiones -----------------------------------------------------------------------------------------------------------

    def _check_catalogs(self, organization_id: str, configuration: op.Configuration) -> None:
        for dimension in configuration.dimensions:
            if catalog_service.get_catalog(dimension.catalog_id).get("organizacion_id") != organization_id:
                raise op.PlanError("PLAN_CONFIGURATION_INVALID", "Cada dimensión debe usar un catálogo de la organización.", 400)

    def _check_labels(self, configuration: op.Configuration) -> None:
        """La llave identifica y la presentacion se muestra: con el mismo campo para ambas el origen no se puede leer al capturar."""

        for dimension in configuration.dimensions:
            try:
                contract = self._members.contract(dimension)
            except op.PlanError:
                continue          # aun sin llave declarada: se vuelve a comprobar al leer las llaves

            if contract["campo_llave_id"] == contract["campo_presentacion_id"]:
                raise op.PlanError("PLAN_CONFIGURATION_INVALID", "El campo de presentación debe ser distinto del campo llave.", 400)

    def _allowed_members(self, plan: op.Plan) -> list[frozenset]:
        return gather(*(lambda item=dimension: self._members(item, plan.organization_id) for dimension in plan.configuration.dimensions))

    def _required(self, plan: op.Plan, period: str, block_key: str) -> list[op.CellKey]:
        """Las celdas obligatorias las calcula el servidor; nunca llegan del cliente."""

        block = next((item for item in plan.configuration.blocks if item.key == block_key), None)

        if block is None:
            raise op.PlanError("PLAN_BLOCK_UNKNOWN", "El bloque no existe en este plan.", 400)

        members = self._allowed_members(plan)
        total = len(block.indicators)

        for values in members:
            total *= len(values)

        if total == 0 or total > MAX_REQUIRED_CELLS:
            raise op.PlanError("PLAN_DIMENSIONS_UNAVAILABLE", "Las dimensiones no tienen llaves o son demasiadas para un bloque.", 409)

        return [op.CellKey(period, block_key, combination, indicator)
                for combination in itertools.product(*(sorted(values) for values in members)) for indicator in block.indicators]

    def _snapshots(self, plan: op.Plan):
        """CL-15: lo que se congela con cada celda publicada. Una llave que dejo de estar vigente no se publica."""

        dimensions = [(self._members.contract(item), dict(self._members.options(item, plan.organization_id))) for item in plan.configuration.dimensions]

        def snapshot(key: op.CellKey) -> tuple[str, ...]:
            if len(key.members) != len(dimensions) or any(member not in labels for member, (_, labels) in zip(key.members, dimensions)):
                raise op.PlanError("PLAN_CELL_INVALID", "La celda usa una llave que no está vigente.", 400)

            return tuple(reference_dimensions.snapshot_cell(contract, member, {"presentacion": labels[member], "estado": "OK"}).to_json()
                         for member, (contract, labels) in zip(key.members, dimensions))

        return snapshot

    # --- configuracion y accesos -----------------------------------------------------------------------------------------------

    def _destinations(self, organization_id: str) -> list[tuple[str, str]]:
        return [pair for pair in self._repo.destinations(organization_id) if is_plan_destination(settings, *pair)]

    def destinations(self, user: dict, organization_id: str) -> list[dict]:
        self._configurer(user, organization_id)
        return [{"proyecto": project, "dataset": dataset} for project, dataset in self._destinations(organization_id)]

    def calendar_table(self, user: dict, organization_id: str) -> dict:
        self._configurer(user, organization_id)
        available, table = self._repo.calendar_table(organization_id)
        return {"disponible": available, "tabla": table}

    def set_calendar_table(self, user: dict, organization_id: str, table: str) -> dict:
        self._configurer(user, organization_id)

        try:
            table = calendar.clean_table(table)
        except op.PlanError as error:
            raise self._http(error, user, organization_id, None) from None

        if not self._repo.calendar_table(organization_id)[0]:
            raise fail(409, "PLAN_CALENDAR_UNAVAILABLE", "La tabla de días todavía no está disponible en este entorno.")

        self._repo.save_calendar_table(organization_id, table, str(user["usuario_id"]))
        self._audit(user, AuditAction.UPDATE_ORGANIZATION, organization_id, None, tabla_dias=table)
        return {"disponible": True, "tabla": table}

    def calendar_periods(self, user: dict, organization_id: str, first: str, months: int, split: str) -> list[dict]:
        self._configurer(user, organization_id)
        table = self._repo.calendar_table(organization_id)[1]

        if not table:
            raise fail(409, "PLAN_CALENDAR_UNAVAILABLE", "La organización no tiene tabla de días.")

        try:
            start, end = calendar.month_range(first, months)
            rows = self._repo.calendar_rows(table, calendar.query(table), start, end, organization_id)
            return calendar.periods(rows, split, first, months)
        except op.PlanError as error:
            raise self._http(error, user, organization_id, None) from None
        except (EnvironmentViolation, GoogleAPICallError):
            raise fail(409, "PLAN_CALENDAR_UNREADABLE", "No se pudo leer la tabla de días. Revisa su ruta, sus columnas y el permiso de lectura.") from None

    def people(self, user: dict, organization_id: str) -> list[dict]:
        """Personas a quienes quien configura puede designar aprobadoras o conceder permisos."""

        self._configurer(user, organization_id)
        return [{"usuario_id": item["usuario_id"], "nombre": item["nombre"], "editor": bool(item.get("es_editor"))} for item in self._repo.people(organization_id)]

    def plan_users(self, user: dict, plan_id: str) -> list[dict]:
        organization_id = self.organization_of(plan_id)
        self._configurer(user, organization_id)
        return self._repo.plan_users(organization_id, plan_id)

    def list_plans(self, user: dict, organization_id: str) -> list[dict]:
        self._require_enabled()
        role = self._role(user, organization_id)

        if can(role, Permission.MANAGE_CATALOG):
            headers = self._repo.list_headers(organization_id)          # quien administra ve todos
        elif can(role, Permission.WRITE_RECORDS):
            headers, granted = gather(lambda: self._repo.list_headers(organization_id), lambda: self._repo.granted_plans(organization_id, str(user["usuario_id"])))
            headers = headers if None in granted else [header for header in headers if header["plan_id"] in granted]          # None = toda la organizacion
        else:
            headers = []

        return [{"plan_id": header["plan_id"], "nombre": header["nombre"]} for header in headers]

    def create(self, user: dict, organization_id: str, name: str, dataset: str, configuration: dict) -> dict:
        self._configurer(user, organization_id)
        name, normalized = clean_name(name)

        for _ in range(MAX_ATTEMPTS):
            try:
                plan = self._create_once(user, organization_id, name, normalized, dataset, configuration)
                break
            except repository.ConcurrentUpdate:
                continue
            except op.PlanError as error:
                raise self._http(error, user, organization_id, None) from None
        else:
            raise fail(409, "PLAN_CONCURRENT_UPDATE", "Hay otros cambios en curso. Vuelve a intentarlo.")

        self._audit(user, AuditAction.OBJECTIVE_PLAN_CREATED, organization_id, plan.plan_id, dataset=dataset)
        return {"plan_id": plan.plan_id, "version": 1}

    def _create_once(self, user: dict, organization_id: str, name: str, normalized: str, dataset: str, configuration: dict) -> op.Plan:
        control = self._repo.control_revision(organization_id)

        if not name:
            raise op.PlanError("PLAN_CONFIGURATION_INVALID", "Indica el nombre del plan.", 400)

        parsed = codec.configuration_from({**configuration, "version": 1})
        self._check_catalogs(organization_id, parsed)
        self._check_labels(parsed)
        actor = op.Actor(str(user["usuario_id"]), frozenset({op.CONFIGURE}))
        organization_approvers = self._repo.approvers(organization_id)
        self._no_self_grant(user, organization_id, None, organization_approvers, parsed.approvers or organization_approvers)
        allowed = self._destinations(organization_id)
        project = next((item for item, name in allowed if name == dataset), op.DESTINATION_PROJECT)          # el proyecto es el de la organizacion, no lo elige quien crea
        plan = op.create_plan(str(uuid.uuid4()), organization_id, project, dataset, allowed, parsed, actor,
                              organization_approvers)
        self._repo.create(plan, name, normalized, actor.user_id, control)

        return plan

    def reconfigure(self, user: dict, plan_id: str, configuration: dict) -> dict:
        def operation(plan, actor):
            parsed = codec.configuration_from(configuration)
            self._check_catalogs(plan.organization_id, parsed)
            self._check_labels(parsed)
            self._no_self_grant(user, plan.organization_id, plan_id, op.designated_approvers(plan), parsed.approvers or plan.organization_approvers)
            return op.reconfigure(plan, parsed, actor, self._now()), parsed.version

        _, version = self._mutate(user, plan_id, operation, AuditAction.OBJECTIVE_PLAN_CONFIGURED)
        return {"version": version}

    def set_approvers(self, user: dict, organization_id: str, users: list[str]) -> dict:
        """Aprobadores de la organizacion. Las aprobaciones de quien salga dejan de valer al publicar o anular."""

        self._configurer(user, organization_id)
        selected = frozenset(item.strip() for item in users if item.strip())

        def write(control):
            self._no_self_grant(user, organization_id, None, self._repo.approvers(organization_id), selected)
            self._repo.replace_approvers(organization_id, selected, str(user["usuario_id"]), control)

        self._access_change(user, organization_id, None, write)
        self._audit(user, AuditAction.OBJECTIVE_PLAN_ACCESS_CHANGED, organization_id, None, aprobadores=len(selected))
        return {"aprobadores": sorted(selected)}

    def set_permissions(self, user: dict, organization_id: str, target: str, plan_id: str | None, capabilities: list[str]) -> dict:
        self._configurer(user, organization_id)
        selected = frozenset(capabilities)

        if not selected <= access.GRANTABLE or not target.strip():
            raise fail(400, "PLAN_PERMISSION_INVALID", "Permiso no reconocido.")

        if plan_id is not None:
            header = self._repo.header(plan_id)

            if header is None or header["organizacion_id"] != organization_id:
                raise fail(404, "PLAN_NOT_FOUND", "Plan no encontrado.")

        target = target.strip()

        def write(control):
            member = self._repo.member(organization_id, target)

            if selected:
                if member is None:
                    raise op.PlanError("PLAN_PERMISSION_INVALID", "El usuario no tiene acceso activo a la organización.", 400)

                # Sobre uno mismo solo se puede QUITAR; y un administrador no toca los permisos de un SUPER_ADMIN.
                if not member["captures"]:
                    raise op.PlanError("PLAN_PERMISSION_INVALID", "Solo se agregan usuarios con rol de editor o superior.", 400)

            if member is not None and member["super_admin"] and not user.get("is_super_admin"):
                raise op.PlanError("PLAN_FORBIDDEN", "Solo un superadministrador cambia los permisos de otro.", 403)

            self._repo.replace_grants(organization_id, plan_id, target, selected, str(user["usuario_id"]), control)

        self._access_change(user, organization_id, plan_id, write)
        self._audit(user, AuditAction.OBJECTIVE_PLAN_ACCESS_CHANGED, organization_id, plan_id, usuario=target, capacidades=sorted(selected))
        return {"capacidades": sorted(selected)}

    def _access_change(self, user: dict, organization_id: str, plan_id: str | None, write) -> None:
        """Comprueba y escribe contra la misma revision del control: si otro cambio entro antes, vuelve a comprobar."""

        for _ in range(MAX_ATTEMPTS):
            try:
                return write(self._repo.control_revision(organization_id))
            except repository.ConcurrentUpdate:
                continue
            except op.PlanError as error:
                raise self._http(error, user, organization_id, plan_id) from None

        raise fail(409, "PLAN_CONCURRENT_UPDATE", "Hay otros cambios en curso. Vuelve a intentarlo.")

    # --- lecturas --------------------------------------------------------------------------------------------------------------

    def _reader(self, user: dict, plan_id: str):
        header, plan, actor = self._context(user, plan_id)

        try:
            actor.require(op.VIEW)
        except op.PlanError as error:
            raise self._http(error, user, plan.organization_id, plan_id) from None

        return header, plan, actor

    def detail(self, user: dict, plan_id: str) -> dict:
        header, plan, actor = self._reader(user, plan_id)
        now = self._now()
        configuration = codec.configuration_to(plan.configuration)

        for item, period in zip(configuration["periods"], plan.configuration.periods):
            item["closed"] = op.period_closed(plan, period, now)

        return {"plan_id": plan_id, "nombre": header["nombre"], "organizacion_id": plan.organization_id, "destino": {"proyecto": plan.project, "dataset": plan.dataset},
                "configuracion": configuration, "aprobadores": sorted(op.designated_approvers(plan)), "capacidades": sorted(actor.capabilities),
                "publicacion_habilitada": settings.objective_plans_publication_enabled}

    def members(self, user: dict, plan_id: str, dimension_key: str) -> list[dict]:
        """Llaves vigentes de una dimension del plan, con su presentacion. El catalogo sale del plan guardado, nunca de la peticion."""

        _, plan, _ = self._reader(user, plan_id)
        dimension = next((item for item in plan.configuration.dimensions if item.key == dimension_key), None)

        if dimension is None:
            raise fail(404, "PLAN_DIMENSION_UNKNOWN", "La dimensión no existe en este plan.")

        try:
            self._check_catalogs(plan.organization_id, plan.configuration)
            found = self._members.options(dimension, plan.organization_id)
        except op.PlanError as error:
            raise self._http(error, user, plan.organization_id, plan_id) from None

        return [{"key": key, "label": label} for key, label in found]

    def block(self, user: dict, plan_id: str, period: str, block_key: str) -> dict:
        _, plan, _ = self._reader(user, plan_id)
        draft = plan.drafts.get((period, block_key), op.Draft(period, block_key))
        published = [{"key": codec.key_to(key), "value": str(cell.value), "version": cell.version, **_frozen_names(cell)}
                     for key, cell in op.current(plan).items() if (key.period, key.block) == (period, block_key)]

        return {"draft_version": draft.version, "digest": op.draft_digest(plan, draft), "approved_by": draft.approved_by, "capturers": sorted(draft.capturers),
                "correction_reason": draft.correction_reason, "reasons": dict(draft.reasons),
                "values": [{"key": codec.key_to(key), "value": str(value)} for key, value in draft.values], "published": published}

    def checks(self, user: dict, plan_id: str, period: str, block_key: str) -> list[dict]:
        _, plan, _ = self._reader(user, plan_id)

        try:
            draft = plan.drafts.get((period, block_key), op.Draft(period, block_key))
            return _public(op.check_publication(plan, draft, self._required(plan, period, block_key)))
        except op.PlanError as error:
            raise self._http(error, user, plan.organization_id, plan_id) from None

    def pending(self, user: dict, plan_id: str) -> list[dict]:
        _, plan, actor = self._context(user, plan_id)

        try:
            return op.pending_approvals(plan, actor)
        except op.PlanError as error:
            raise self._http(error, user, plan.organization_id, plan_id) from None

    def history(self, user: dict, plan_id: str, period: str | None, block_key: str | None, as_of: datetime | None, limit: int, offset: int) -> dict:
        """Versiones anteriores: quien puede ver el plan ve quien cambio que (decision del Owner, 29-12)."""

        _, plan, _ = self._reader(user, plan_id)

        if as_of is not None and as_of.tzinfo is None:
            raise fail(400, "PLAN_TIME_WITHOUT_ZONE", "La fecha de la consulta no indica zona horaria.")

        published_at = {batch.batch_id: batch for batch in plan.batches}
        rows = [codec.cell_to_row(cell, published_at[cell.batch_id]) for cell in plan.cells
                if (period is None or cell.key.period == period) and (block_key is None or cell.key.block == block_key)
                and (as_of is None or published_at[cell.batch_id].published_at <= as_of)]
        rows.sort(key=lambda row: row["fecha_publicacion"], reverse=True)

        page = rows[offset:offset + limit]
        # El editor no puede listar personas: el nombre de quien publico viaja con cada fila.
        names = {item["usuario_id"]: item["nombre"] for item in self._repo.people(plan.organization_id)} if page else {}

        return {"total": len(rows), "versiones": [{**row, "publicado_por_nombre": names.get(row["publicado_por"])} for row in page]}

    # --- captura, aprobacion, publicacion -------------------------------------------------------------------------------------

    def save_draft(self, user: dict, plan_id: str, period: str, block_key: str, base_version: int, changes: list[dict], correction_reason: str | None,
                   reasons: dict | None, idempotency_key: str | None = None) -> dict:
        """Guardar publica en la misma escritura (decision del Owner, 29-12). Con la publicacion apagada o sin clave de operacion solo queda el borrador."""

        publishing = bool(idempotency_key) and settings.objective_plans_publication_enabled

        def operation(plan, actor):
            if publishing:
                repeated = next((batch for batch in plan.batches if batch.idempotency_key == idempotency_key and (batch.period, batch.block) == (period, block_key)), None)

                if repeated is not None:          # reintento de algo ya publicado: sin filas nuevas
                    draft = plan.drafts.get((period, block_key), op.Draft(period, block_key))
                    return plan, {"draft_version": draft.version, "publicado": True, "celdas": repeated.cells}

            values = {op.CellKey(period, block_key, tuple(item["members"]), item["indicator"]): item.get("value") for item in changes}
            written = [key for key, value in values.items() if value is not None and str(value).strip() != ""]

            if written:
                allowed = self._allowed_members(plan)

                if any(len(key.members) != len(allowed) or any(member not in options for member, options in zip(key.members, allowed)) for key in written):
                    raise op.PlanError("PLAN_CELL_INVALID", "La celda usa una llave que no está vigente.", 400)

            updated = op.save_draft(plan, period, block_key, values, base_version, actor, correction_reason, reasons, now=self._now())
            draft = updated.drafts[(period, block_key)]
            saved = {"draft_version": draft.version, "publicado": False, "celdas": 0}

            if not publishing or not draft.values:
                return updated, saved

            known = next((item for item in plan.configuration.periods if item.key == period), None)

            if known is None:
                raise op.PlanError("PLAN_PERIOD_UNKNOWN", "El periodo no existe en el calendario del plan.", 400)

            try:
                published, batch = op.publish(updated, known, block_key, idempotency_key, self._required(updated, period, block_key), actor, self._now(),
                                              self._snapshots(updated))
            except op.PlanError as error:
                if error.code == "PLAN_NO_CHANGES":          # lo capturado ya es lo publicado
                    return updated, saved

                raise

            return published, {**saved, "publicado": True, "celdas": batch.cells}

        action = AuditAction.OBJECTIVE_PLAN_PUBLISHED if publishing else AuditAction.OBJECTIVE_PLAN_DRAFT_SAVED
        _, result = self._mutate(user, plan_id, operation, action, periodo=period, bloque=block_key)
        return result

    def approve(self, user: dict, plan_id: str, period: str, block_key: str, draft_version: int, digest: str) -> dict:
        def operation(plan, actor):
            return op.approve(plan, period, block_key, draft_version, actor, self._now(), digest), None

        self._mutate(user, plan_id, operation, AuditAction.OBJECTIVE_PLAN_APPROVED, periodo=period, bloque=block_key, version=draft_version)
        return {"draft_version": draft_version, "aprobado": True}

    def _publication_open(self) -> None:
        self._require_enabled()

        if not settings.objective_plans_publication_enabled:
            raise fail(409, "PLAN_PUBLICATION_BLOCKED", "La publicación de planes está bloqueada hasta validar la concurrencia real.")

    def publish(self, user: dict, plan_id: str, period: str, block_key: str, idempotency_key: str, digest: str | None = None) -> dict:
        self._publication_open()

        def operation(plan, actor):
            known = next((item for item in plan.configuration.periods if item.key == period), None)

            if known is None:
                raise op.PlanError("PLAN_PERIOD_UNKNOWN", "El periodo no existe en el calendario del plan.", 400)

            return op.publish(plan, known, block_key, idempotency_key, self._required(plan, period, block_key), actor, self._now(), self._snapshots(plan), digest)

        _, batch = self._mutate(user, plan_id, operation, AuditAction.OBJECTIVE_PLAN_PUBLISHED, periodo=period, bloque=block_key)
        return {"lote_id": batch.batch_id, "celdas": batch.cells, "version_bloque": batch.block_version}

    # --- anulacion y reapertura ------------------------------------------------------------------------------------------------

    def approve_void(self, user: dict, plan_id: str, key: dict, reason: str) -> dict:
        def operation(plan, actor):
            return op.approve_void(plan, codec.key_from(key), reason, actor, self._now()), None

        self._mutate(user, plan_id, operation, AuditAction.OBJECTIVE_PLAN_APPROVED, anulacion=True)
        return {"aprobado": True}

    def void(self, user: dict, plan_id: str, key: dict, reason: str, idempotency_key: str) -> dict:
        self._publication_open()

        def operation(plan, actor):
            return op.void_cell(plan, codec.key_from(key), reason, idempotency_key, actor, self._now()), None

        self._mutate(user, plan_id, operation, AuditAction.OBJECTIVE_PLAN_VOIDED, motivo=reason)
        return {"anulada": True}

    def approve_reopen(self, user: dict, plan_id: str, period: str, reason: str) -> dict:
        def operation(plan, actor):
            return op.approve_reopen(plan, period, reason, actor, self._now()), None

        self._mutate(user, plan_id, operation, AuditAction.OBJECTIVE_PLAN_APPROVED, periodo=period, reapertura=True)
        return {"aprobado": True}

    def reopen(self, user: dict, plan_id: str, period: str, reason: str) -> dict:
        def operation(plan, actor):
            return op.reopen_period(plan, period, reason, actor, self._now()), None

        self._mutate(user, plan_id, operation, AuditAction.OBJECTIVE_PLAN_PERIOD_REOPENED, periodo=period, motivo=reason)
        return {"reabierto": True}


objective_plan_service = ObjectivePlanService()
