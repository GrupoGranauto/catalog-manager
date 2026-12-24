"""CL-M3: constancia de auditoria de las escrituras rechazadas porque falta el control de integridad (409 REFERENCE_CONTROL_MISSING).

Misma accion y forma que la activacion y el retiro de llaves (`reference_key_service._audit_control`): resultado REJECTED, 409, recurso de control, organizacion y catalogo, SIN valores
capturados. Un evento por rechazo. Fail-open: nunca lanza y nunca cambia la respuesta. Solo LEE (la fila del catalogo y, si hace falta, el conteo de cada control): no crea ni repara nada.

Dos puntos de entrada:
  * el manejador HTTP (`reference_rejection_handler`): toda escritura cuyo rechazo llega a la respuesta, con el usuario autenticado de la peticion;
  * `record` directo: donde el rechazo se absorbe (renombrado de imagen y limpieza), con el usuario de la operacion.
"""

import functools
import logging
import uuid

from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.services import reference_control as rc
from app.services import reference_keys as rk
from app.services.audit_service import AuditAction, Outcome, audit_service

logger = logging.getLogger(__name__)


def _control(name: str) -> rc.Control:
    scope = rc.SCOPE_CATALOG if name.startswith("ref_ctl_c_") else rc.SCOPE_ORGANIZATION

    return rc.control_for(scope, str(uuid.UUID(hex=name[-32:])))


def _missing_control(names: tuple) -> rc.Control | None:
    """El control ausente entre los que tomaba la escritura, en el orden de bloqueo. None si no se puede determinar (no se adivina)."""

    controls = [_control(name) for name in names]

    if len(controls) == 1:
        return controls[0]

    try:
        return next((control for control in controls if not rc.exists(control)), None)
    except Exception as error:  # noqa: BLE001
        logger.warning("reference_control_audit_probe_failed error=%s", type(error).__name__)
        return None


def _organization_of(catalog_id: str) -> str | None:
    from app.services.catalog_service import catalog_service

    try:
        return catalog_service.get_catalog_row_any_status(catalog_id).get("organizacion_id")
    except Exception as error:  # noqa: BLE001
        logger.warning("reference_control_audit_organization_unavailable error=%s", type(error).__name__)
        return None


def record(actor: dict | None, error: Exception, *, catalog_id: str | None = None, organization_id: str | None = None, once: str | None = None) -> None:
    """Registra el evento si `error` es un rechazo por control ausente que aun no lo tiene. Cualquier otra cosa no hace nada.

    `once` identifica un trabajo que se reintenta solo (p. ej. una operacion de imagen): como mucho una fila para el, aunque cada reintento vuelva a fallar."""

    if not isinstance(error, rk.ReferenceKeyRejection) or error.code != rk.REFERENCE_CONTROL_MISSING or error.audited:
        return

    try:
        from app.services.reference_key_service import CONTROL_RESOURCE

        if not actor:
            logger.error("reference_control_missing_unaudited reason=no_actor")
            return

        error.audited = True
        catalog_id = error.control_catalog_id or catalog_id
        control = _missing_control(error.control_names)
        write = functools.partial(audit_service.event_once, once) if once else audit_service.event
        write(
            actor, AuditAction.REFERENCE_CONTROL_MISSING, outcome=Outcome.REJECTED, status_code=error.status_code,
            organization_id=organization_id or (_organization_of(catalog_id) if catalog_id else None), catalog_id=catalog_id,
            resource_type=CONTROL_RESOURCE, resource_id=control.name if control else None, metadata={"scope": control.scope} if control else None,
        )
    except Exception as failure:  # noqa: BLE001 - la auditoria nunca cambia la respuesta
        logger.error("reference_control_audit_failed error=%s", type(failure).__name__)


async def reference_rejection_handler(request, error: rk.ReferenceKeyRejection):
    """Antes, la constancia del control ausente; despues, el manejador de HTTPException de la app: misma respuesta y mismo conteo de 400 (DASH-02) que cualquier otra."""

    if error.code == rk.REFERENCE_CONTROL_MISSING:
        await run_in_threadpool(
            record, getattr(request.state, "current_user", None), error, catalog_id=request.path_params.get("catalog_id"),
        )

    app = request.scope.get("app")
    handler = getattr(app, "exception_handlers", {}).get(StarletteHTTPException, http_exception_handler)

    return await handler(request, error)
