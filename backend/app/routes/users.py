from fastapi import APIRouter, Body, Depends

from app.services.audit_service import audit_service
from app.services.auth_service import auth_service
from app.utils.auth import get_current_user, require_super_admin


router = APIRouter(
    prefix="/users",
    tags=["Users"],
    dependencies=[Depends(require_super_admin)],
)


@router.get("/organizations/{organization_id}/roles")
def get_organization_roles(organization_id: str):
    roles = auth_service.list_organization_roles(organization_id)

    return {
        "total": len(roles),
        "data": roles,
    }


@router.post("/organizations/{organization_id}/roles")
def assign_organization_role(
    organization_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    result = auth_service.assign_role(
        organization_id=organization_id,
        email=data["email"],
        rol=data["rol"],
    )

    audit_service.log(
        usuario_id=current_user["usuario_id"],
        accion="ASSIGN_ROLE",
        organizacion_id=organization_id,
        campo=data["email"],
        valor_nuevo=data["rol"],
    )

    return result


@router.get("/organizations/{organization_id}/audit")
def get_organization_audit(organization_id: str, limit: int = 100):
    events = audit_service.list_events(
        organization_id=organization_id, limit=limit
    )

    return {
        "total": len(events),
        "data": events,
    }


@router.delete("/roles/{usuario_organizacion_id}")
def revoke_organization_role(
    usuario_organizacion_id: str,
    current_user: dict = Depends(get_current_user),
):
    result = auth_service.revoke_role(usuario_organizacion_id)

    audit_service.log(
        usuario_id=current_user["usuario_id"],
        accion="REVOKE_ROLE",
        campo=usuario_organizacion_id,
    )

    return result
