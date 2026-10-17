from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routes.auth import router as auth_router
from app.routes.health import router as health_router
from app.routes.organizations import router as organizations_router
from app.routes.images import router as images_router
from app.routes.catalogs import router as catalogs_router
from app.routes.users import router as users_router


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="API para el gestor multiempresa de catalogos"
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(organizations_router)
app.include_router(images_router)
app.include_router(catalogs_router)
app.include_router(users_router)


@app.get("/")
def root():
    return {
        "application": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment
    }