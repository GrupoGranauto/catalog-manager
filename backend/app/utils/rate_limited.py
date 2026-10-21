"""A-15: dependencia de FastAPI que aplica el limite de frecuencia (ver rate_limit.py).

Se agrega con `dependencies=[Depends(enforce_rate_limit)]` al incluir cada router en main.py (health
y la raiz quedan fuera). Depende de `get_current_user`: FastAPI lo evalua UNA vez por peticion, asi que
la identidad es la ya verificada por A-02 y un token invalido sigue siendo 401 antes de contar nada.
Los preflight CORS (OPTIONS) los responde CORSMiddleware antes de llegar aqui: no consumen cuota.
"""

from fastapi import Depends, Request

from app.utils.auth import get_current_user
from app.utils.rate_limit import check_user_rate_limit


async def enforce_rate_limit(request: Request, current_user: dict = Depends(get_current_user)) -> None:
    check_user_rate_limit(request, current_user)
