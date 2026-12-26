import logging
import re
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import settings
from app.environments import describe
from app.routes.access import router as access_router
from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from app.routes.auth import public_router as auth_public_router
from app.routes.health import router as health_router
from app.routes.dashboard import general_router as dashboard_general_router, router as dashboard_router
from app.routes.organizations import router as organizations_router
from app.routes.images import router as images_router
from app.routes.catalogs import router as catalogs_router
from app.routes.users import router as users_router
from app.routes.me import router as me_router
from app.routes.objective_plans import router as objective_plans_router
from app.services import objective_plan_consumer
from app.services.ftp_service import (
    MSG_FILENAME as MSG_FTP_FILENAME,
    MSG_PATH as MSG_FTP_PATH,
    UnsafeFtpPath,
    UnsafeFtpValue,
)
from app.services.branding_service import LOGO_MAX_REQUEST_SIZE
from app.services import image_deferred
from app.services.image_operations import log_startup_mode as log_image_operations_mode
from app.services.image_service import MAX_UPLOAD_REQUEST_SIZE
from app.services.keyed_audit import ReconcileScheduler
from app.services.reference_keys import ReferenceKeyRejection
from app.services.reference_rejection_audit import reference_rejection_handler
from app.services.record_idempotency import log_startup_mode as log_idempotency_mode
from app.services.required_enforcement import log_startup_mode as log_enforcement_mode
from app.services.required_observation import log_startup_mode
from app.services.tabular_file_service import (
    MAX_IMPORT_REQUEST_SIZE,
    MSG_TOO_LARGE as IMPORT_TOO_LARGE_DETAIL,
)
from app.utils import validation_metrics
from app.utils.body_limit import BodySizeLimitMiddleware
from app.utils.cache import metadata_cache
from app.utils.rate_limited import enforce_rate_limit
from app.utils.timing_middleware import TimingMiddleware
from app.utils.security_headers import SecurityHeadersMiddleware
from app.utils.error_handling import (
    REQUEST_ID_HEADER,
    RequestIdMiddleware,
    UnhandledErrorMiddleware,
    configure_logging,
    unhandled_exception_handler,
)

configure_logging()

# A-21: el entorno y los recursos activos quedan en el log de arranque (sin secretos).
logging.getLogger("app").info("Catalog Manager starting %s", describe(settings))
# PHASE-4A / E1: sin esta linea no habria evidencia del modo efectivo del observador (en "off" no registra nada mas).
log_startup_mode()
log_enforcement_mode()
log_idempotency_mode()
log_image_operations_mode()
image_deferred.log_startup_mode()


# En produccion no se publica la documentacion interactiva de la API.
docs_kwargs = (
    {"docs_url": None, "redoc_url": None, "openapi_url": None}
    if settings.is_production
    else {}
)



@asynccontextmanager
async def lifespan(_app):
    # E2: la conciliacion de auditoria solo arranca con AUDIT_RECONCILE=hourly (por defecto no se crea ningun hilo).
    scheduler = ReconcileScheduler()
    image_deferred.start()

    if scheduler.start():
        logging.getLogger("app").info("audit_reconcile_scheduler_started")

    try:
        yield
    finally:
        scheduler.stop()
        validation_metrics.flush(force=True)


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    version=settings.app_version,
    description="API para el gestor multiempresa de catalogos",
    **docs_kwargs,
)


@app.exception_handler(UnsafeFtpValue)
async def unsafe_ftp_value_handler(request, error: UnsafeFtpValue):
    # Red de seguridad: un nombre o ruta FTP no permitido es siempre un 400
    # generico (sin el valor recibido ni detalles del servidor), nunca un 500.
    detail = MSG_FTP_PATH if isinstance(error, UnsafeFtpPath) else MSG_FTP_FILENAME
    validation_metrics.record(getattr(request, "scope", None))

    return JSONResponse(status_code=400, content={"detail": detail})


@app.exception_handler(StarletteHTTPException)
async def counted_http_exception_handler(request, error: StarletteHTTPException):
    # DASH-02: los 400 se cuentan en agregado; la respuesta es la de FastAPI, sin cambios.
    if error.status_code == 400:
        validation_metrics.record(request.scope, error.detail)

    return await http_exception_handler(request, error)


# CL-M3: una escritura rechazada por falta del control de referencias queda auditada; la respuesta no cambia.
app.add_exception_handler(ReferenceKeyRejection, reference_rejection_handler)


# A-10: red de seguridad para lo que escape de UnhandledErrorMiddleware (ver mas abajo).
app.add_exception_handler(Exception, unhandled_exception_handler)


# PERF-4: las preferencias propias (contar una apertura, fijar o quitar un favorito) solo escriben en
# preferencias_catalogo, que no pasa por el cache de metadatos. Vaciarlo en cada apertura de catalogo
# obligaba a releer organizaciones, catalogos y campos de BigQuery en la siguiente peticion de todos.
PREFERENCE_WRITES = [
    (method, re.compile(path))
    for method, path in (
        ("POST", r"/organizations/[^/]+/catalogs/[^/]+/usage/?"),
        ("POST", r"/organizations/[^/]+/favorites/[^/]+/?"),
        ("DELETE", r"/organizations/[^/]+/favorites/[^/]+/?"),
    )
]


def writes_metadata(method: str, path: str) -> bool:
    if method in ("GET", "HEAD", "OPTIONS"):
        return False

    return not any(method == allowed and pattern.fullmatch(path) for allowed, pattern in PREFERENCE_WRITES)


@app.middleware("http")
async def clear_metadata_cache_after_writes(request, call_next):
    # Red de seguridad: tras cualquier peticion que pueda escribir, se vacia el
    # cache de metadatos para que la siguiente lectura vea el cambio.
    try:
        return await call_next(request)
    finally:
        if writes_metadata(request.method, request.url.path):
            metadata_cache.clear()

        validation_metrics.flush()


# A-07: la subida de imagenes se corta durante la recepcion si pasa de 5 MB (+ multipart).
# Se agrega ANTES que CORS para quedar por dentro: asi el 413 lleva cabeceras CORS.
IMAGE_UPLOAD_RULES = [
    ("POST", r"/images/catalogs/[^/]+/records/[^/]+/?", MAX_UPLOAD_REQUEST_SIZE),
    # E3: la foto y los datos del registro, que tienen el mismo margen que el resto del formulario.
    ("POST", r"/catalogs/[^/]+/records/with-image/?", MAX_UPLOAD_REQUEST_SIZE),
]

# Logo de la organizacion: 2 MB (+ multipart), con su propio mensaje; el limite de las fotos de registros (5 MB) no cambia.
LOGO_RULES = [("PUT", r"/organizations/[^/]+/logo/?", LOGO_MAX_REQUEST_SIZE)]

# Fotografia de perfil (PNG de 1 MB en base64): se corta durante la recepcion.
PROFILE_PHOTO_RULES = [
    ("PUT", r"/me/photo/?", 1_600_000),
    ("POST", r"/access/users/?", 1_600_000),
    ("PUT", r"/access/users/[^/]+/?", 1_600_000),
    ("POST", r"/auth/username-login/?", 4_096),
]

# A-08: igual para las importaciones CSV/XLSX, con su propio limite (10 MB) y mensaje; el
# limite de imagenes (5 MB) no cambia.
IMPORT_RULES = [
    ("POST", r"/catalogs/preview-file", MAX_IMPORT_REQUEST_SIZE),
    ("POST", r"/catalogs/import-file", MAX_IMPORT_REQUEST_SIZE),
    ("POST", r"/catalogs/[^/]+/import-records", MAX_IMPORT_REQUEST_SIZE),
    ("POST", r"/catalogs/[^/]+/import-preview", MAX_IMPORT_REQUEST_SIZE),
]

# PERF-4: cualquier otra escritura es JSON chico (registros, campos, accesos, filtros). Sin este tope, el
# cuerpo se recibia entero, aun sin token, antes de responder 401.
DEFAULT_MAX_REQUEST_SIZE = 1_000_000
OWN_LIMIT_ROUTES = [
    (method, path) for method, path, _ in IMAGE_UPLOAD_RULES + LOGO_RULES + PROFILE_PHOTO_RULES + IMPORT_RULES
]

app.add_middleware(BodySizeLimitMiddleware, rules=IMAGE_UPLOAD_RULES)
app.add_middleware(BodySizeLimitMiddleware, rules=LOGO_RULES, detail="La imagen supera el límite de 2 MB")
app.add_middleware(BodySizeLimitMiddleware, rules=PROFILE_PHOTO_RULES, detail="La petición supera el tamaño permitido")
app.add_middleware(BodySizeLimitMiddleware, rules=IMPORT_RULES, detail=IMPORT_TOO_LARGE_DETAIL)
app.add_middleware(
    BodySizeLimitMiddleware,
    rules=[(method, r".*", DEFAULT_MAX_REQUEST_SIZE) for method in ("POST", "PUT", "PATCH", "DELETE")],
    detail="La petición supera el tamaño permitido",
    exclude=OWN_LIMIT_ROUTES,
)

# A-10: un error inesperado se vuelve un 500 generico (traceback solo en el log). Va por
# dentro de CORS (para que el 500 lleve cabeceras CORS) y por fuera de los limites de cuerpo.
app.add_middleware(UnhandledErrorMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    expose_headers=[REQUEST_ID_HEADER, "Retry-After"],
)

# PERF-1: mide cada peticion (por dentro de RequestId: reutiliza su id; por fuera de CORS: ve la respuesta final).
app.add_middleware(
    TimingMiddleware,
    enabled=settings.perf_timing_enabled,
    server_timing=settings.perf_server_timing,
    log_operations=settings.perf_log_operations,
    allowed_origins=settings.cors_origins_list,
)

# A-10: el mas externo, para que X-Request-ID salga en todas las respuestas (200, 401, 413,
# 500, preflight). Debe agregarse el ULTIMO.
app.add_middleware(RequestIdMiddleware)

# A-14: cabeceras defensivas en TODA respuesta de la API; el mas externo de todos.
app.add_middleware(SecurityHeadersMiddleware, production=settings.is_production)


app.include_router(health_router)   # sin limite: lo usa el monitoreo (y la raiz "/" tampoco lo lleva)

# A-15: limite de frecuencia por usuario y categoria en TODAS las rutas autenticadas. La categoria sale
# de la plantilla de la ruta (app/utils/rate_limit.py: POLICY_TABLE); los preflight CORS no llegan aqui.
RATE_LIMITED = [Depends(enforce_rate_limit)]

app.include_router(auth_router, dependencies=RATE_LIMITED)
app.include_router(auth_public_router)   # sin sesion: limite propio por IP y nombre de usuario
app.include_router(organizations_router, dependencies=RATE_LIMITED)
app.include_router(dashboard_router, dependencies=RATE_LIMITED)
app.include_router(dashboard_general_router, dependencies=RATE_LIMITED)
app.include_router(images_router, dependencies=RATE_LIMITED)
app.include_router(catalogs_router, dependencies=RATE_LIMITED)
app.include_router(users_router, dependencies=RATE_LIMITED)
app.include_router(admin_router, dependencies=RATE_LIMITED)
app.include_router(access_router, dependencies=RATE_LIMITED)
app.include_router(me_router, dependencies=RATE_LIMITED)
app.include_router(objective_plans_router, dependencies=RATE_LIMITED)   # apagado: 404 tras autenticar
objective_plan_consumer.register()   # con los planes apagados no registra nada


@app.get("/")
def root():
    return {
        "application": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment
    }
