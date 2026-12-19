from fastapi import APIRouter

router = APIRouter(
    prefix="/health",
    tags=["Health"]
)


# PERF-5: async a proposito. Una ruta sincrona espera un hilo libre del threadpool; con todos ocupados por consultas
# lentas, el healthcheck fallaria aunque el proceso siguiera vivo.
@router.get("")
async def health_check():
    return {
        "status": "ok",
        "message": "Catalog Manager API funcionando"
    }