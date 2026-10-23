from fastapi import APIRouter, Body, Depends, HTTPException

from app.services.audit_service import audit_service
from app.services.access_service import access_service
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
    # Pagina antigua de roles: ahora pasa por el servicio central de accesos (/access). Solo ADMIN; VIEWER/EDITOR se conceden desde /accesos porque
    # necesitan catalogos. La auditoria (ORG_ROLE_GRANTED / ORG_ROLE_CHANGED) la registra el servicio.
    return access_service.assign_admin_by_email(current_user, organization_id, data["email"], data["rol"])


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
    # Revoca por el servicio central: baja logica del vinculo y de sus catalogos, proteccion del ultimo ADMIN, cache y auditoria (ORG_ROLE_REVOKED).
    return access_service.revoke_organization(current_user, usuario_organizacion_id)