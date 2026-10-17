from fastapi import APIRouter, Depends

from app.services.catalog_service import catalog_service
from app.utils.auth import require_super_admin


# Vistas globales (entre organizaciones): solo SUPER_ADMIN.
router = APIRouter(
    prefix="/admin",
    tags=["Admin"],
    dependencies=[Depends(require_super_admin)],
)


@router.get("/deletion-requests")
def list_deletion_requests():
    requests = catalog_service.list_deletion_requests()

    return {
        "total": len(requests),
        "data": requests,
    }
