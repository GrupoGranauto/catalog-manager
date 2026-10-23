from fastapi import APIRouter, Depends

from app.utils.auth import get_current_user
from app.utils.authorization import can_manage_access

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
