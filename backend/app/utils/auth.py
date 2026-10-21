import re

from fastapi import Depends, Header, HTTPException, Request

from app.services.auth_service import auth_service, unauthorized
from app.utils.rate_limit import client_ip, guard_auth_failures, record_auth_failure

# Un ID token de Firebase mide ~1-2 KB; por encima de esto no se procesa.
MAX_TOKEN_LENGTH = 4096

# Forma JWT: tres segmentos base64url separados por punto.
JWT_PATTERN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def extract_bearer_token(authorization: str | None) -> str:
    """Valida `Authorization: Bearer <token>` antes de cualquier trabajo
    costoso. Cualquier problema es un 401 generico (nunca incluye el token)."""

    if not authorization or not authorization.startswith("Bearer "):
        raise unauthorized()

    token = authorization.removeprefix("Bearer ").strip()

    if (
        not token
        or len(token) > MAX_TOKEN_LENGTH
        or not JWT_PATTERN.fullmatch(token)
    ):
        raise unauthorized()

    return token


def get_current_user(request: Request, authorization: str | None = Header(default=None)) -> dict:
    # Los errores de autenticacion (401) y de acceso (403) los lanza
    # resolve_current_user como HTTPException con mensajes genericos.
    ip = client_ip(request)

    try:
        token = extract_bearer_token(authorization)
    except HTTPException:
        record_auth_failure(ip)
        raise

    # A-15: una IP con demasiados fallos de autenticacion ya no gasta criptografia ni BigQuery en
    # tokens nuevos (429); los tokens ya validados (cache de 60 s) siguen pasando.
    guard_auth_failures(ip, auth_service.is_token_cached(token))

    try:
        return auth_service.resolve_current_user(token)
    except HTTPException as error:
        if error.status_code in (401, 403):
            record_auth_failure(ip)

        raise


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
