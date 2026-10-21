from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from app.routes.health import router as health_router
from app.routes.organizations import router as organizations_router
from app.routes.images import router as images_router
from app.routes.catalogs import router as catalogs_router
from app.routes.users import router as users_router
from app.services.ftp_service import UnsafeFtpValue
from app.services.image_service import MAX_UPLOAD_REQUEST_SIZE
from app.services.tabular_file_service import (
    MAX_IMPORT_REQUEST_SIZE,
    MSG_TOO_LARGE as IMPORT_TOO_LARGE_DETAIL,
)
from app.utils.body_limit import BodySizeLimitMiddleware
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


@app.exception_handler(UnsafeFtpValue)
async def unsafe_ftp_value_handler(request, error: UnsafeFtpValue):
    # Red de seguridad: un nombre o ruta FTP no permitido es siempre un 400
    # generico (sin el valor recibido ni detalles del servidor), nunca un 500.
    return JSONResponse(status_code=400, content={"detail": str(error)})


@app.middleware("http")
async def clear_metadata_cache_after_writes(request, call_next):
    # Red de seguridad: tras cualquier peticion que pueda escribir, se vacia el
    # cache de metadatos para que la siguiente lectura vea el cambio.
    try:
        return await call_next(request)
    finally:
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            metadata_cache.clear()


# A-07: la subida de imagenes se corta durante la recepcion si pasa de 5 MB (+ multipart).
# Se agrega ANTES que CORS para quedar por dentro: asi el 413 lleva cabeceras CORS.
app.add_middleware(
    BodySizeLimitMiddleware,
    rules=[("POST", r"/images/catalogs/[^/]+/records/[^/]+/?", MAX_UPLOAD_REQUEST_SIZE)],
)

# A-08: igual para las importaciones CSV/XLSX, con su propio limite (10 MB) y mensaje; el
# limite de imagenes (5 MB) no cambia.
app.add_middleware(
    BodySizeLimitMiddleware,
    rules=[
        ("POST", r"/catalogs/preview-file", MAX_IMPORT_REQUEST_SIZE),
        ("POST", r"/catalogs/import-file", MAX_IMPORT_REQUEST_SIZE),
        ("POST", r"/catalogs/[^/]+/import-records", MAX_IMPORT_REQUEST_SIZE),
    ],
    detail=IMPORT_TOO_LARGE_DETAIL,
)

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
