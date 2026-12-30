"""CAT-OBJETIVOS (F28): API de los planes de objetivos. Contrato en docs/prototipos/cat-objetivos-contrato-api.md.

Cada ruta pasa por la autorizacion central (rol en la organizacion REAL del plan) y delega en `objective_plan_service`, que exige ademas concesion o ser aprobador. Ningun cuerpo lleva usuario, proyecto, capturistas ni aprobador.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from app.services.objective_plan_service import objective_plan_service as service
from app.utils.auth import get_current_user, require_super_admin
from app.utils.authorization import Permission, authorize_organization

router = APIRouter(prefix="/objective-plans", tags=["Objective plans"])

User = Depends(get_current_user)
Key = Field(min_length=1, max_length=200)
Reason = Field(min_length=1, max_length=500)


class NewPlan(BaseModel):
    organizacion_id: str = Key
    nombre: str = Field(min_length=1, max_length=120)
    dataset: str = Key
    configuracion: dict


class Users(BaseModel):
    organizacion_id: str = Key
    usuarios: list[str] = Field(max_length=100)


class Grant(BaseModel):
    organizacion_id: str = Key
    usuario_id: str = Key
    plan_id: str | None = Field(default=None, max_length=200)
    capacidades: list[str] = Field(max_length=10)


class Change(BaseModel):
    members: list[str] = Field(min_length=1, max_length=2)
    indicator: str = Key
    value: str | None = Field(default=None, max_length=50)


class DraftBody(BaseModel):
    base_version: int = Field(ge=0)
    changes: list[Change] = Field(max_length=5000)
    correction_reason: str | None = Field(default=None, max_length=500)
    reasons: dict[str, str] | None = None


class Approval(BaseModel):
    draft_version: int = Field(ge=1)
    digest: str = Field(min_length=64, max_length=64)


class CellBody(BaseModel):
    period: str = Key
    block: str = Key
    members: list[str] = Field(min_length=1, max_length=2)
    indicator: str = Key


class VoidBody(BaseModel):
    cell: CellBody
    reason: str = Reason


class ReasonBody(BaseModel):
    reason: str = Reason


def idempotency_key(value: str | None = Header(default=None, alias="Idempotency-Key")) -> str:
    if not value or len(value) > 200:
        raise HTTPException(status_code=428, detail={"code": "PLAN_IDEMPOTENCY_REQUIRED", "message": "Falta la clave de la operación."})

    return value


@router.get("/destinations")
def destinations(organizacion_id: str, user: dict = User):
    authorize_organization(user, organizacion_id, Permission.MANAGE_CATALOG)
    return service.destinations(user, organizacion_id)


class CalendarTable(BaseModel):
    organizacion_id: str = Key
    tabla: str = Field(max_length=300)


@router.get("/calendar-table")
def calendar_table(organizacion_id: str, user: dict = User):
    authorize_organization(user, organizacion_id, Permission.MANAGE_CATALOG)
    return service.calendar_table(user, organizacion_id)


@router.put("/calendar-table", dependencies=[Depends(require_super_admin)])
def set_calendar_table(body: CalendarTable, user: dict = User):
    authorize_organization(user, body.organizacion_id, Permission.MANAGE_CATALOG)
    return service.set_calendar_table(user, body.organizacion_id, body.tabla)


@router.get("/calendar")
def calendar_periods(organizacion_id: str, desde: str = Query(max_length=7), meses: int = Query(ge=1, le=24), dividir: str = Query(max_length=10), user: dict = User):
    authorize_organization(user, organizacion_id, Permission.MANAGE_CATALOG)
    return service.calendar_periods(user, organizacion_id, desde, meses, dividir)


@router.get("/people")
def people(organizacion_id: str, user: dict = User):
    authorize_organization(user, organizacion_id, Permission.MANAGE_CATALOG)
    return service.people(user, organizacion_id)


@router.put("/approvers")
def set_approvers(body: Users, user: dict = User):
    authorize_organization(user, body.organizacion_id, Permission.MANAGE_CATALOG)
    return service.set_approvers(user, body.organizacion_id, body.usuarios)


@router.put("/permissions")
def set_permissions(body: Grant, user: dict = User):
    authorize_organization(user, body.organizacion_id, Permission.MANAGE_CATALOG)
    return service.set_permissions(user, body.organizacion_id, body.usuario_id, body.plan_id, body.capacidades)


@router.get("/{plan_id}/users")
def plan_users(plan_id: str, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.MANAGE_CATALOG)
    return service.plan_users(user, plan_id)


@router.get("")
def list_plans(organizacion_id: str, user: dict = User):
    authorize_organization(user, organizacion_id, Permission.READ)
    return service.list_plans(user, organizacion_id)


@router.post("", status_code=201)
def create_plan(body: NewPlan, user: dict = User):
    authorize_organization(user, body.organizacion_id, Permission.MANAGE_CATALOG)
    return service.create(user, body.organizacion_id, body.nombre, body.dataset, body.configuracion)


@router.get("/{plan_id}")
def plan_detail(plan_id: str, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.detail(user, plan_id)


@router.put("/{plan_id}/configuration")
def reconfigure(plan_id: str, configuration: dict, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.MANAGE_CATALOG)
    return service.reconfigure(user, plan_id, configuration)


@router.get("/{plan_id}/pending-approvals")
def pending_approvals(plan_id: str, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.pending(user, plan_id)


@router.get("/{plan_id}/dimensions/{dimension}/members")
def dimension_members(plan_id: str, dimension: str, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.members(user, plan_id, dimension)


@router.get("/{plan_id}/history")
def history(plan_id: str, periodo: str | None = None, bloque: str | None = None, as_of: datetime | None = None,
            limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0), user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.history(user, plan_id, periodo, bloque, as_of, limit, offset)


@router.get("/{plan_id}/periods/{period}/blocks/{block}")
def block_detail(plan_id: str, period: str, block: str, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.block(user, plan_id, period, block)


@router.put("/{plan_id}/periods/{period}/blocks/{block}/draft")
def save_draft(plan_id: str, period: str, block: str, body: DraftBody, user: dict = User, key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200)):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.save_draft(user, plan_id, period, block, body.base_version, [item.model_dump() for item in body.changes], body.correction_reason, body.reasons, key)


@router.get("/{plan_id}/periods/{period}/blocks/{block}/checks")
def checks(plan_id: str, period: str, block: str, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.checks(user, plan_id, period, block)


@router.post("/{plan_id}/periods/{period}/blocks/{block}/approval")
def approve(plan_id: str, period: str, block: str, body: Approval, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.approve(user, plan_id, period, block, body.draft_version, body.digest)


@router.post("/{plan_id}/periods/{period}/blocks/{block}/publish")
def publish(plan_id: str, period: str, block: str, body: Approval, user: dict = User, key: str = Depends(idempotency_key)):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.publish(user, plan_id, period, block, key, body.digest)


@router.post("/{plan_id}/periods/{period}/reopen-approval")
def approve_reopen(plan_id: str, period: str, body: ReasonBody, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.approve_reopen(user, plan_id, period, body.reason)


@router.post("/{plan_id}/periods/{period}/reopen")
def reopen(plan_id: str, period: str, body: ReasonBody, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.reopen(user, plan_id, period, body.reason)


@router.post("/{plan_id}/void-approvals")
def approve_void(plan_id: str, body: VoidBody, user: dict = User):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.approve_void(user, plan_id, body.cell.model_dump(), body.reason)


@router.post("/{plan_id}/voids")
def void_cell(plan_id: str, body: VoidBody, user: dict = User, key: str = Depends(idempotency_key)):
    authorize_organization(user, service.organization_of(plan_id), Permission.READ)
    return service.void(user, plan_id, body.cell.model_dump(), body.reason, key)
