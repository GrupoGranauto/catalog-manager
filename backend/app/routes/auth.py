from fastapi import APIRouter, Depends

from app.utils.auth import get_current_user

router = APIRouter(
    prefix="/auth",
    tags=["Auth"],
)


@router.get("/me")
def get_me(current_user: dict = Depends(get_current_user)):
    # Los catalogos autorizados son internos de autorizacion: el frontend no los necesita (el backend ya filtra cada respuesta).
    return {key: value for key, value in current_user.items() if key != "catalog_grants"}
