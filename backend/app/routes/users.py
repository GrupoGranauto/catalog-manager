from fastapi import APIRouter, Body, Depends, HTTPException

from app.services.audit_service import AuditAction, audit_service, mask_email
from app.services.auth_service import auth_service
from app.services.bq_policy import MAX_AUDIT_LIMIT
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

    # A-16: alta de alta importancia. El usuario objetivo va enmascarado (nunca el correo completo) y el
    # identificador del vinculo usuario-organizacion permite investigarlo.
    audit_service.event(
        current_user,
        AuditAction.ASSIGN_ROLE,
        organization_id=organization_id,
        field=mask_email(data["email"]),
        after=str(data["rol"]).upper(),
        resource_type="usuario_organizacion",
        resource_id=result.get("usuario_organizacion_id"),
        metadata={
            "rol": str(data["rol"]).upper(),
            "rol_existente": result.get("rol_existente", False),
            "usuario_pendiente": result.get("usuario_pendiente", False),
        },
    )

    return result


@router.get("/organizations/{organization_id}/audit")
def get_organization_audit(organization_id: str, limit: int = 100):
    # A-09: sin tope, `limit` permitia pedir cualquier cantidad de eventos.
    if not 1 <= limit <= MAX_AUDIT_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"limit debe ser un entero entre 1 y {MAX_AUDIT_LIMIT}",
        )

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
    # Antes de revocar se lee el vinculo para que el evento diga a que organizacion y rol afecto.
    assignment = auth_service.get_role_assignment(usuario_organizacion_id) or {}

    result = auth_service.revoke_role(usuario_organizacion_id)

    audit_service.event(
        current_user,
        AuditAction.REVOKE_ROLE,
        organization_id=assignment.get("organizacion_id"),
        before=assignment.get("rol"),
        resource_type="usuario_organizacion",
        resource_id=usuario_organizacion_id,
        metadata={"rol": assignment.get("rol")},
    )

    return result
