from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from app.routes.health import router as health_router
from app.routes.organizations import router as organizations_router
from app.routes.images import router as images_router
from app.routes.catalogs import router as catalogs_router
from app.routes.users import router as users_router
from app.utils.cache import metadata_cache


# En produccion no se publica la documentacion interactiva de la API.
docs_kwargs = (
    {"docs_url": None, "redoc_url": None, "openapi_url": None}
    if settings.is_production
    else {}
)

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="API para el gestor multiempresa de catalogos",
    **docs_kwargs,
)


@app.middleware("http")
async def clear_metadata_cache_after_writes(request, call_next):
    # Red de seguridad: tras cualquier peticion que pueda escribir, se vacia el
    # cache de metadatos para que la siguiente lectura vea el cambio.
    try:
        return await call_next(request)
    finally:
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            metadata_cache.clear()


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(organizations_router)
app.include_router(images_router)
app.include_router(catalogs_router)
app.include_router(users_router)
app.include_router(admin_router)


@app.get("/")
def root():
    return {
        "application": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment
    }
