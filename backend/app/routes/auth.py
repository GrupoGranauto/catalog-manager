from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.services.email_login import username_login
from app.utils.auth import get_current_user
from app.utils.authorization import can_manage_access
from app.utils.rate_limit import client_ip

router = APIRouter(
    prefix="/auth",
    tags=["Auth"],
)


@router.get("/me")
def get_me(current_user: dict = Depends(get_current_user)):
    # Los catalogos autorizados son internos de autorizacion: el frontend no los necesita (el backend ya filtra cada respuesta).
    me = {key: value for key, value in current_user.items() if key != "catalog_grants"}
    # Pista de presentacion para el menu: la autorizacion real de /access la decide el backend en cada peticion.
    me["can_manage_access"] = can_manage_access(current_user)

    return me


# Sin sesion todavia: va en un router aparte, fuera del limite por usuario (tiene el suyo, por IP y por nombre).
public_router = APIRouter(prefix="/auth", tags=["Auth"])


class UsernameLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(max_length=64)
    password: str = Field(max_length=128)


@public_router.post("/username-login")
def login_with_username(data: UsernameLogin, request: Request):
    """Devuelve el correo SOLO si la contrasena es correcta; el navegador inicia sesion con Firebase como siempre. No emite tokens ni crea usuarios."""

    return {"email": username_login.resolve(data.username, data.password, client_ip(request))}
