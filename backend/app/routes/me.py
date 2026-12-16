"""Datos propios del usuario autenticado: `/me`. Ninguna ruta acepta un `usuario_id`: siempre es quien llama."""

from collections import OrderedDict

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app.services.access_service import access_service
from app.services.auth_service import auth_service
from app.services.user_profile import user_profile_service
from app.utils.auth import extract_bearer_token, get_current_user
from app.utils.authorization import Permission, authorize_organization

router = APIRouter(prefix="/me", tags=["Me"])

# Copia en memoria de las ultimas fotografias leidas, por referencia (nombre aleatorio e inmutable): evita abrir FTPS en cada peticion.
_PHOTOS: OrderedDict[str, bytes] = OrderedDict()
_PHOTOS_MAX = 32


def current_claims(current_user: dict = Depends(get_current_user), authorization: str | None = Header(default=None)):
    """Claims del token YA aceptado por get_current_user (uid de Firebase y telefono verificado). Se leen solo si la operacion los necesita."""

    return lambda: auth_service.verify_token(extract_bearer_token(authorization))


class ProfileUpdate(BaseModel):
    nombre: str | None = Field(default=None, max_length=400)
    telefono: str | None = Field(default=None, max_length=40)


class Photo(BaseModel):
    foto: str = Field(default="", max_length=1_500_000)


class EmailChange(BaseModel):
    email: str = Field(default="", max_length=254)


class LastOrganization(BaseModel):
    organizacion_id: str | None = Field(default=None, max_length=100)


@router.get("/profile")
def get_profile(current_user: dict = Depends(get_current_user)):
    return user_profile_service.get(current_user)


@router.put("/profile")
def update_profile(data: ProfileUpdate, current_user: dict = Depends(get_current_user), claims=Depends(current_claims)):
    verified = claims().get("phone_number") if data.telefono else None

    return user_profile_service.update(current_user, nombre=data.nombre, telefono=data.telefono, verified_phone=verified)


@router.get("/photo")
def get_photo(current_user: dict = Depends(get_current_user), if_none_match: str | None = Header(default=None)):
    """Solo la fotografia propia. La cache es privada, se revalida siempre y varia con la credencial: no puede servirse a otra persona."""

    found = user_profile_service.photo(current_user["usuario_id"])

    if found is None:
        raise HTTPException(status_code=404, detail="Sin fotografía.")

    version, reference = found
    headers = {"ETag": f'"{version}"', "Cache-Control": "private, no-cache", "Vary": "Authorization", "X-Content-Type-Options": "nosniff"}

    if if_none_match == headers["ETag"]:
        return Response(status_code=304, headers=headers)

    content = _PHOTOS.get(reference)

    if content is None:
        content = user_profile_service.photo_bytes(reference)
        _PHOTOS[reference] = content

        while len(_PHOTOS) > _PHOTOS_MAX:
            _PHOTOS.popitem(last=False)

    return Response(content=content, media_type="image/png", headers=headers)


@router.put("/photo")
def set_photo(data: Photo, current_user: dict = Depends(get_current_user)):
    user_profile_service.set_photo(current_user, current_user["usuario_id"], data.foto)

    return user_profile_service.get(current_user)


@router.delete("/photo")
def remove_photo(current_user: dict = Depends(get_current_user)):
    user_profile_service.remove_photo(current_user, current_user["usuario_id"])

    return user_profile_service.get(current_user)


@router.post("/photo/restore")
def restore_photo(current_user: dict = Depends(get_current_user)):
    user_profile_service.restore_photo(current_user, current_user["usuario_id"])

    return user_profile_service.get(current_user)


@router.post("/email-change")
def request_email_change(data: EmailChange, current_user: dict = Depends(get_current_user), claims=Depends(current_claims)):
    return user_profile_service.request_email_change(
        current_user, lambda: claims()["sub"], data.email, taken=lambda email: access_service.repo.find_user_by_email(email) is not None
    )


@router.put("/last-organization")
def set_last_organization(data: LastOrganization, current_user: dict = Depends(get_current_user)):
    if data.organizacion_id:
        authorize_organization(current_user, data.organizacion_id, Permission.READ)     # solo una organizacion a la que se tiene acceso

    return user_profile_service.set_last_organization(current_user, data.organizacion_id)
