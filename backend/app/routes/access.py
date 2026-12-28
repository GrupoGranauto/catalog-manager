"""Administracion global de accesos: `/access`. Lo usa la pantalla `/accesos` (ADMIN y SUPER_ADMIN).

VIEWER y EDITOR reciben 403 en TODAS las rutas (dependencia a nivel de router): el menu del frontend solo es una pista. El alcance de cada
operacion (que organizaciones puede administrar el actor) lo calcula `AccessService` en el servidor; ningun `organizacion_id` del cliente decide.
Reglas completas en app/services/access_service.py y docs/administracion-accesos.md.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.services.access_service import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, access_service
from app.services.job_titles import job_title_service
from app.services.user_lifecycle import user_lifecycle_service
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


class NewAccess(Strict):
    organizacion_id: str = Field(min_length=1, max_length=100)
    rol: str = Field(max_length=20)
    catalogo_ids: list[str] = Field(default_factory=list, max_length=100)


class NewUser(Strict):
    email: str = Field(max_length=254)
    # Alta integral (opcional): sin estos campos la ruta se comporta como siempre.
    nombre: str | None = Field(default=None, max_length=400)
    telefono: str | None = Field(default=None, max_length=40)
    nombre_usuario: str | None = Field(default=None, max_length=64)
    puesto_id: str | None = Field(default=None, max_length=64)
    foto: str | None = Field(default=None, max_length=1_500_000)
    password: str | None = Field(default=None, max_length=128)
    accesos: list[NewAccess] = Field(default_factory=list, max_length=20)


class GrantOrganization(Strict):
    usuario_id: str = Field(min_length=1, max_length=100)
    organizacion_id: str = Field(min_length=1, max_length=100)
    rol: str = Field(max_length=20)
    catalogo_ids: list[str] = Field(default_factory=list, max_length=100)


class ChangeRole(Strict):
    rol: str = Field(max_length=20)
    catalogo_ids: list[str] = Field(default_factory=list, max_length=100)
    # Solo al pasar de ADMIN a VIEWER/EDITOR a alguien con varias organizaciones: catalogos de las demas.
    catalogos_por_organizacion: dict[str, list[str]] = Field(default_factory=dict, max_length=20)
    confirm_last_admin: bool = False


class Deactivation(Strict):
    confirm_last_admin: bool = False


class UserData(Strict):
    nombre: str | None = Field(default=None, max_length=400)
    foto: str | None = Field(default=None, max_length=1_500_000)
    nombre_usuario: str | None = Field(default=None, max_length=64)
    puesto_id: str | None = Field(default=None, max_length=64)
    telefono: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=254)
    password: str | None = Field(default=None, max_length=128, repr=False)


class JobTitle(Strict):
    nombre: str = Field(max_length=200)


class JobTitleUpdate(JobTitle):
    activo: bool = True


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
    return access_service.create_full_user(
        current_user, data.email, nombre=data.nombre, telefono=data.telefono, nombre_usuario=data.nombre_usuario, puesto_id=data.puesto_id,
        foto=data.foto, password=data.password, accesos=[access.model_dump() for access in data.accesos],
    )


@router.put("/users/{usuario_id}")
def update_user(usuario_id: str, data: UserData, current_user: dict = Depends(require_access_admin)):
    return access_service.update_user(
        current_user, usuario_id, nombre=data.nombre, nombre_usuario=data.nombre_usuario, puesto_id=data.puesto_id, foto=data.foto,
        telefono=data.telefono, email=data.email, password=data.password,
    )


@router.get("/users/{usuario_id}/photo")
def get_user_photo(usuario_id: str, current_user: dict = Depends(require_access_admin)):
    """Fotografia de otra persona: solo para quien la administra. Cache privada y revalidada siempre."""

    found = access_service.photo_of(current_user, usuario_id)

    if found is None:
        raise HTTPException(status_code=404, detail="Sin fotografía.")

    headers = {"Cache-Control": "private, no-store", "Vary": "Authorization", "X-Content-Type-Options": "nosniff"}

    return Response(content=access_service.profiles.photo_bytes(found[1]), media_type="image/png", headers=headers)


@router.post("/users/{usuario_id}/deactivate")
def deactivate_user(usuario_id: str, data: Deactivation, current_user: dict = Depends(require_access_admin)):
    return user_lifecycle_service.deactivate(current_user, usuario_id, data.confirm_last_admin)


@router.post("/users/{usuario_id}/reactivate")
def reactivate_user(usuario_id: str, current_user: dict = Depends(get_current_user)):
    return user_lifecycle_service.reactivate(current_user, usuario_id)


@router.post("/users/{usuario_id}/deletion-request")
def request_user_deletion(usuario_id: str, data: Deactivation, current_user: dict = Depends(require_access_admin)):
    return user_lifecycle_service.request_deletion(current_user, usuario_id, data.confirm_last_admin)


@router.get("/job-titles")
def list_job_titles():
    return job_title_service.list()


@router.post("/job-titles")
def create_job_title(data: JobTitle, current_user: dict = Depends(require_access_admin)):
    return job_title_service.create(current_user, data.nombre)


@router.put("/job-titles/{puesto_id}")
def update_job_title(puesto_id: str, data: JobTitleUpdate, current_user: dict = Depends(require_access_admin)):
    return job_title_service.update(current_user, puesto_id, data.nombre, data.activo)


@router.post("/organizations")
def grant_organization(data: GrantOrganization, current_user: dict = Depends(require_access_admin)):
    return access_service.grant_organization(
        current_user, usuario_id=data.usuario_id, organizacion_id=data.organizacion_id, rol=data.rol, catalogo_ids=data.catalogo_ids
    )


@router.put("/organizations/{usuario_organizacion_id}")
def change_role(usuario_organizacion_id: str, data: ChangeRole, current_user: dict = Depends(require_access_admin)):
    return access_service.change_role(
        current_user, usuario_organizacion_id, data.rol, data.catalogo_ids, confirm_last_admin=data.confirm_last_admin,
        catalogos_por_organizacion=data.catalogos_por_organizacion,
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
