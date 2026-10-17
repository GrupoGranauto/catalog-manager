from fastapi import Depends, Header, HTTPException

from app.services.auth_service import auth_service


def get_current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Falta el token de autenticacion",
        )

    token = authorization.removeprefix("Bearer ").strip()

    try:
        return auth_service.resolve_current_user(token)
    except ValueError as error:
        raise HTTPException(
            status_code=401,
            detail=f"Token invalido: {error}",
        )


def require_super_admin(
    current_user: dict = Depends(get_current_user),
) -> dict:
    if not current_user.get("is_super_admin"):
        raise HTTPException(
            status_code=403,
            detail="Requiere rol SUPER_ADMIN",
        )

    return current_user


def check_org_permission(
    current_user: dict,
    organization_id: str,
    allowed_roles: set[str],
) -> None:
    if current_user.get("is_super_admin"):
        return

    for role in current_user.get("roles", []):
        if (
            role["organizacion_id"] == organization_id
            and role["rol"] in allowed_roles
        ):
            return

    raise HTTPException(
        status_code=403,
        detail="No tienes permiso para esta accion en esta organizacion",
    )
