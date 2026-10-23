"""Administracion global de accesos: `/access`. Lo usa la pantalla `/accesos` (ADMIN y SUPER_ADMIN).

VIEWER y EDITOR reciben 403 en TODAS las rutas (dependencia a nivel de router): el menu del frontend solo es una pista. El alcance de cada
operacion (que organizaciones puede administrar el actor) lo calcula `AccessService` en el servidor; ningun `organizacion_id` del cliente decide.
Reglas completas en app/services/access_service.py y docs/administracion-accesos.md.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.services.access_service import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, access_service
from app.utils.auth import get_current_user
from app.utils.authorization import can_manage_access

MSG_ACCESS_ADMIN_REQUIRED = "No tienes permiso para administrar accesos."


def require_access_admin(current_user: dict = Depends(get_current_user)) -> dict:
    if not can_manage_access(current_user):
        raise HTTPException(status_code=403, detail={"code": "ACCESS_ADMIN_REQUIRED", "message": MSG_ACCESS_ADMIN_REQUIRED})

    return current_user


router = APIRouter(prefix="/access", tags=["Access"], dependencies=[Depends(require_access_admin)])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewUser(Strict):
    email: str = Field(max_length=254)


class GrantOrganization(Strict):
    usuario_id: str = Field(min_length=1, max_length=100)
    organizacion_id: str = Field(min_length=1, max_length=100)
    rol: str = Field(max_length=20)
    catalogo_ids: list[str] = Field(default_factory=list, max_length=100)


class ChangeRole(Strict):
    rol: str = Field(max_length=20)
    catalogo_ids: list[str] = Field(default_factory=list, max_length=100)
    confirm_last_admin: bool = False


class AddCatalogs(Strict):
    catalogo_ids: list[str] = Field(min_length=1, max_length=100)


@router.get("/options")
def get_options(current_user: dict = Depends(require_access_admin)):
    return access_service.options(current_user)


@router.get("/users")
def list_users(
    search: str | None = Query(default=None, max_length=100),
    organization_id: str | None = Query(default=None, max_length=100),
    rol: str | None = Query(default=None, max_length=20),
    estado: str | None = Query(default=None, max_length=30),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    current_user: dict = Depends(require_access_admin),
):
    return access_service.list_users(
        current_user, search=search, organization_id=organization_id, rol=rol, estado=estado, page=page, page_size=page_size
    )


@router.post("/users")
def create_user(data: NewUser, current_user: dict = Depends(require_access_admin)):
    return access_service.create_user(current_user, data.email)


@router.post("/organizations")
def grant_organization(data: GrantOrganization, current_user: dict = Depends(require_access_admin)):
    return access_service.grant_organization(
        current_user, usuario_id=data.usuario_id, organizacion_id=data.organizacion_id, rol=data.rol, catalogo_ids=data.catalogo_ids
    )


@router.put("/organizations/{usuario_organizacion_id}")
def change_role(usuario_organizacion_id: str, data: ChangeRole, current_user: dict = Depends(require_access_admin)):
    return access_service.change_role(
        current_user, usuario_organizacion_id, data.rol, data.catalogo_ids, confirm_last_admin=data.confirm_last_admin
    )


@router.delete("/organizations/{usuario_organizacion_id}")
def revoke_organization(
    usuario_organizacion_id: str,
    confirm_last_admin: bool = Query(default=False),
    current_user: dict = Depends(require_access_admin),
):
    return access_service.revoke_organization(current_user, usuario_organizacion_id, confirm_last_admin=confirm_last_admin)


@router.post("/organizations/{usuario_organizacion_id}/catalogs")
def add_catalogs(usuario_organizacion_id: str, data: AddCatalogs, current_user: dict = Depends(require_access_admin)):
    return access_service.add_catalogs(current_user, usuario_organizacion_id, data.catalogo_ids)


@router.delete("/organizations/{usuario_organizacion_id}/catalogs/{catalogo_id}")
def revoke_catalog(usuario_organizacion_id: str, catalogo_id: str, current_user: dict = Depends(require_access_admin)):
    return access_service.revoke_catalog(current_user, usuario_organizacion_id, catalogo_id)
