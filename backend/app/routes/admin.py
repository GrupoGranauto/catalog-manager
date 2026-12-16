from fastapi import APIRouter, Depends

from app.services import image_operations
from app.services.audit_service import AuditAction, audit_service
from app.services.catalog_service import catalog_service
from app.services.image_cleanup_service import image_cleanup_service
from app.services.user_lifecycle import user_lifecycle_service
from app.utils.auth import get_current_user, require_super_admin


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


@router.get("/user-deletion-requests")
def list_user_deletion_requests():
    return user_lifecycle_service.list_requests()


@router.post("/user-deletion-requests/{usuario_id}/approve")
def approve_user_deletion(usuario_id: str, current_user: dict = Depends(get_current_user)):
    return user_lifecycle_service.approve_deletion(current_user, usuario_id)


@router.post("/user-deletion-requests/{usuario_id}/reject")
def reject_user_deletion(usuario_id: str, current_user: dict = Depends(get_current_user)):
    return user_lifecycle_service.reject_deletion(current_user, usuario_id)


@router.post("/image-cleanup/retry")
def retry_image_cleanup(current_user: dict = Depends(get_current_user)):
    """A-28: reintenta la limpieza pendiente de imagenes de registros eliminados (mover a la papelera). El estado vive en
    BigQuery, asi que funciona desde cualquier instancia. No recibe parametros: nada del cliente decide que se mueve."""

    summary = image_cleanup_service.process_pending()

    # E3: termina o deshace las operaciones con foto abandonadas. Apagada, la respuesta es la de siempre.
    if image_operations.honors():
        summary = {**summary, "image_operations": image_operations.sweep()}

    audit_service.event(
        current_user,
        AuditAction.IMAGE_TRASHED,
        metadata={
            "processed": summary["processed"],
            "completed": summary["COMPLETED"],
            "failed": summary["FAILED"],
            "missing": summary["MISSING"],
            "shared": summary["SKIPPED_SHARED"],
            **({"image_operations": summary["image_operations"]} if "image_operations" in summary else {}),
        },
    )

    return summary
