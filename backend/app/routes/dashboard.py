"""Inicio, Analisis y estadisticas, y preferencias de catalogos (favoritos y uso) de una organizacion.

Autorizacion: leer la organizacion (`Permission.READ`, que ya exige tener al menos un catalogo asignado a VIEWER/EDITOR). Lo que cada rol recibe lo decide
`dashboard_service` en el servidor. Las preferencias son siempre las de quien llama: ninguna ruta acepta un `usuario_id`.
"""

from fastapi import APIRouter, Depends, HTTPException

from app.services import catalog_preferences
from app.services.dashboard_service import dashboard_service, resolve_period
from app.utils.auth import get_current_user
from app.utils.authorization import Permission, authorize_catalog, authorize_organization, catalog_scope

router = APIRouter(
    prefix="/organizations",
    tags=["Dashboard"],
    dependencies=[Depends(get_current_user)],
)


# Resumen general: indicadores consolidados de las organizaciones de la persona (la ruta no recibe organizacion: el alcance sale de sus roles).
general_router = APIRouter(
    prefix="/dashboard",
    tags=["Dashboard"],
    dependencies=[Depends(get_current_user)],
)


@general_router.get("/overview")
def get_general_overview(refresh: bool = False, current_user: dict = Depends(get_current_user)):
    """Resumen de TODAS las organizaciones autorizadas. `refresh=true` recalcula (actualizacion manual); sin el, se reutiliza el resultado reciente."""

    return dashboard_service.general(current_user, refresh=refresh)


@router.get("/{organization_id}/dashboard")
def get_dashboard(organization_id: str, refresh: bool = False, current_user: dict = Depends(get_current_user)):
    """Resumen de la organizacion para el rol efectivo de quien pregunta. Sin consultas analiticas. `refresh=true` recalcula (actualizacion manual)."""

    context = authorize_organization(current_user, organization_id, Permission.READ)

    return dashboard_service.overview(current_user, organization_id, context.role, refresh=refresh)


@router.get("/{organization_id}/analytics")
def get_analytics(
    organization_id: str,
    period: str | None = None,
    start: str | None = None,
    end: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    """Graficas de la organizacion. El periodo (mes actual por omision) solo afecta a las metricas temporales, que son exclusivas de ADMIN y SUPER_ADMIN."""

    context = authorize_organization(current_user, organization_id, Permission.READ)

    return dashboard_service.analytics(current_user, organization_id, context.role, resolve_period(period, start, end))


@router.get("/{organization_id}/favorites")
def get_favorites(organization_id: str, current_user: dict = Depends(get_current_user)):
    """Identificadores de los favoritos PROPIOS (una sola lectura, sin conteos): para dibujar la estrella en el listado de catalogos. Solo catalogos autorizados."""

    authorize_organization(current_user, organization_id, Permission.READ)
    preferences = catalog_preferences.read(current_user["usuario_id"], organization_id)
    scope = catalog_scope(current_user, organization_id)
    favorites = sorted(
        catalog_id for catalog_id, item in preferences["items"].items()
        if item["favorito"] and (scope is None or catalog_id in scope)
    )

    return {"disponible": preferences["available"], "favoritos": favorites}


@router.post("/{organization_id}/favorites/{catalog_id}")
def add_favorite(organization_id: str, catalog_id: str, current_user: dict = Depends(get_current_user)):
    """Fija un favorito PROPIO. Solo de un catalogo al que se tiene acceso en esa organizacion."""

    authorize_catalog(current_user, catalog_id, Permission.READ, organization_id=organization_id)
    preferences = catalog_preferences.read(current_user["usuario_id"], organization_id)

    if preferences["available"]:
        scope = catalog_scope(current_user, organization_id)
        others = [
            other for other, item in preferences["items"].items()
            if item["favorito"] and other != catalog_id and (scope is None or other in scope)
        ]

        if len(others) >= catalog_preferences.FAVORITE_LIMIT:
            raise HTTPException(status_code=409, detail=catalog_preferences.MSG_FAVORITE_LIMIT)

    catalog_preferences.set_favorite(current_user["usuario_id"], organization_id, catalog_id, True)

    return {"status": "ok", "favorito": True}


@router.delete("/{organization_id}/favorites/{catalog_id}")
def remove_favorite(organization_id: str, catalog_id: str, current_user: dict = Depends(get_current_user)):
    """Quita un favorito PROPIO (la misma autorizacion que fijarlo)."""

    authorize_catalog(current_user, catalog_id, Permission.READ, organization_id=organization_id)
    catalog_preferences.set_favorite(current_user["usuario_id"], organization_id, catalog_id, False)

    return {"status": "ok", "favorito": False}


@router.post("/{organization_id}/catalogs/{catalog_id}/usage")
def record_usage(organization_id: str, catalog_id: str, current_user: dict = Depends(get_current_user)):
    """Cuenta la apertura de un catalogo (base de los frecuentes). Como mucho una vez cada 30 minutos por catalogo y persona."""

    authorize_catalog(current_user, catalog_id, Permission.READ, organization_id=organization_id)
    catalog_preferences.record_use(current_user["usuario_id"], organization_id, catalog_id)

    return {"status": "ok"}
