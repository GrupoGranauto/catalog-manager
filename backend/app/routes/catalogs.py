import asyncio
import datetime
import hashlib
import json
import logging
import os
import threading
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, Header, HTTPException, Response, UploadFile
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.services import hermosillo
from app.services import catalog_type, catalog_vigencia, field_names, image_deferred, image_operations, import_config, record_idempotency, reference_guard, reference_read, saved_filters
from app.services.bigquery_service import bigquery_service
from app.services import temporal_versions
from app.services.temporal_service import temporal_service
from app.services.audit_service import MAX_TEXT, AuditAction, Outcome, audit_service
from app.services.catalog_export_service import catalog_export_service
from app.services.catalog_dataset_service import CatalogDatasetRejection
from app.services.catalog_import_service import catalog_import_service
from app.services.bq_policy import MAX_FILTERS_PARAM_LENGTH, QueryBudgetExceeded
from app.services.catalog_service import MSG_RECORD_CREATED, UNSET, CalculatedFieldRejection, CatalogIntegrityRejection, ExportTooLarge, UnmanagedTableError, catalog_service
from app.services.image_cleanup_service import image_cleanup_service
from app.services.ftp_service import (
    ALLOWED_IMAGE_EXTENSIONS,
    UnsafeFtpFilename,
    UnsafeFtpPath,
    UnsafeFtpValue,
    ftp_service,
)
from app.services.image_service import process_uploaded_image, processing_slots, read_upload_limited
from app.services.tabular_file_service import read_import_upload
from app.services.catalog_folders import images_folder
from app.services.visibility import serialize_catalog, serialize_catalogs, serialize_fields
from app.utils.audit_archive import emit_archive
from app.utils.auth import get_current_user, require_super_admin
from app.utils.authorization import Permission, authorize_catalog, authorize_organization, can, catalog_scope
from app.utils.ops_events import emit_error

logger = logging.getLogger(__name__)

# Leer/procesar archivos tabulares cuesta CPU y memoria: se limita cuantos a la vez.
MAX_CONCURRENT_IMPORTS = 3
_import_slots = asyncio.Semaphore(MAX_CONCURRENT_IMPORTS)

# PERF-5: cada exportacion descarga hasta el tope de filas y arma el archivo en memoria. Sin limite, varias grandes a la
# vez podian presionar la memoria del servidor (compartido con otras aplicaciones). La ruta es sincrona: semaforo de hilos.
MAX_CONCURRENT_EXPORTS = 3
EXPORT_WAIT_SECONDS = 30
MSG_EXPORT_BUSY = "Hay varias exportaciones en curso. Intenta de nuevo en un momento."
_export_slots = threading.BoundedSemaphore(MAX_CONCURRENT_EXPORTS)


@contextmanager
def export_slot():
    if not _export_slots.acquire(timeout=EXPORT_WAIT_SECONDS):
        raise HTTPException(status_code=503, detail=MSG_EXPORT_BUSY, headers={"Retry-After": str(EXPORT_WAIT_SECONDS)})

    try:
        yield
    finally:
        _export_slots.release()


def parse_filters_param(raw: str | None) -> list:
    """`filters` llega como JSON en la URL (GET): se acota su tamano y su forma antes de usarlo."""

    if not raw:
        return []

    if len(raw) > MAX_FILTERS_PARAM_LENGTH:
        raise HTTPException(status_code=400, detail="Los filtros son demasiado grandes")

    try:
        parsed = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Los filtros no son validos")

    if not isinstance(parsed, list):
        raise HTTPException(status_code=400, detail="Los filtros no son validos")

    return parsed


def audit_query_rejection(current_user, organization_id, catalog_id, operation, reason="QueryBudgetExceeded"):
    """Constancia (metadatos minimos, sin SQL ni filas) de una consulta rechazada por limite."""

    audit_service.event(
        current_user,
        AuditAction.QUERY_REJECTED_LIMIT,
        outcome=Outcome.REJECTED,
        status_code=400 if reason == "ExportTooLarge" else 422,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=operation,
        metadata={"motivo": reason},
    )


def audit_operation_error(current_user, action, error, **context):
    """Constancia de una operacion sensible que no termino. HTTPException 4xx = REJECTED (el sistema la
    rechazo a proposito: permiso, validacion, limite); cualquier otra cosa = FAILURE (fallo inesperado).
    Solo el estado HTTP: nunca el mensaje de la excepcion (puede traer SQL, rutas o datos)."""

    if isinstance(error, HTTPException) and error.status_code < 500:
        outcome, status = Outcome.REJECTED, error.status_code
    else:
        outcome, status = Outcome.FAILURE, getattr(error, "status_code", 500)

    audit_service.event(current_user, action, outcome=outcome, status_code=status, **context)


def audit_temporal_rejection(current_user, action, error, organization_id, catalog_id, entidad_id=None):
    """Constancia REJECTED de una operacion de historial por vigencia: codigo estable (y la entidad si se conoce); sin valores ni mensajes de BigQuery."""

    metadata = {"code": error.code}

    if entidad_id:
        metadata["entity_id"] = entidad_id

    audit_service.event(
        current_user, action, outcome=Outcome.REJECTED, status_code=error.status_code, organization_id=organization_id, catalog_id=catalog_id, metadata=metadata,
    )


def audit_temporal_success(current_user, action, result, organization_id, catalog_id):
    """Constancia de una operacion de historial: actor (en el evento), catalogo, entidad, version y fecha efectiva; NUNCA valores de negocio ni snapshots."""

    metadata = {"entity_id": result.get("entidad_id"), "version": result.get("version")}
    effective = result.get("vigencia_desde") or result.get("fecha_baja")

    if effective:
        metadata["effective_date"] = effective

    if result.get("changed_fields"):
        metadata["changed_fields"] = result["changed_fields"]

    audit_service.event(current_user, action, organization_id=organization_id, catalog_id=catalog_id, record_id=result.get("registro_id"), metadata=metadata)


def record_overwritten_values(current_user, action, organization_id, catalog_id, record_id, changes, metadata=None):
    """Constancia PREVIA de los valores que una escritura va a sobrescribir: un evento por campo (`valor_anterior` → `valor_nuevo`), en partes si no caben. A diferencia del resto de la auditoria
    (fail-open), si no se puede registrar se rechaza la operacion con 503 y no se escribe nada."""

    def parts(value):
        text = None if value is None else str(value)

        return [text] if not text else [text[i:i + MAX_TEXT] for i in range(0, len(text), MAX_TEXT)]

    for name, before, after in changes:
        old, new = parts(before), parts(after)
        total = max(len(old), len(new))

        for index in range(total):
            written = audit_service.event(
                current_user, action, organization_id=organization_id, catalog_id=catalog_id, record_id=record_id, field=name,
                before=old[index] if index < len(old) else None, after=new[index] if index < len(new) else None,
                metadata={**(metadata or {}), "momento": "previo", "parte": index + 1, "partes": total},
            )

            if not written:
                raise HTTPException(status_code=503, detail="No se pudo registrar la auditoría, así que no se modificó el registro. Inténtalo de nuevo.")


def calculated_field_metadata(result: dict) -> dict | None:
    """Metadata de auditoria de un campo calculado: SOLO que es calculado, la operacion y los NOMBRES de sus dependencias (ni datos, ni SQL, ni la formula completa).
    Un campo normal no lleva metadata (el evento es el de siempre)."""

    if not result.get("calculado"):
        return None

    metadata = {"calculated": True, "operation": result.get("operacion"), "dependencies": result.get("dependencias")}

    return {key: value for key, value in metadata.items() if value is not None}


def audit_calculated_rejection(current_user, action, rejection, organization_id, catalog_id, field):
    """Constancia (REJECTED) de un rechazo propio de los campos calculados: formula invalida, dependencias, conversion o bandera apagada. Solo el codigo del motivo."""

    audit_operation_error(
        current_user, action, rejection,
        organization_id=organization_id, catalog_id=catalog_id, field=field,
        metadata={"calculated": True, "reason": rejection.code},
    )


def audit_integrity_rejection(current_user, action, rejection, organization_id, catalog_id, field):
    """Constancia (REJECTED) de un rechazo de integridad del catalogo (imagenes). Solo el codigo del motivo."""

    audit_operation_error(
        current_user, action, rejection,
        organization_id=organization_id, catalog_id=catalog_id, field=field,
        metadata={"reason": rejection.code},
    )


def parse_json_form(name: str, raw: str | None, expected: type):
    """Parametro de formulario con JSON: vacio -> valor vacio; JSON roto o de otro tipo -> 400
    (antes json.loads sin proteger daba 500)."""

    if not raw:
        return expected()

    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail=f"Parámetro {name} no válido")

    if not isinstance(parsed, expected):
        raise HTTPException(status_code=400, detail=f"Parámetro {name} no válido")

    return parsed


def validate_image_name_value(catalog: dict, data: dict) -> None:
    """En catalogos con imagenes, el campo que nombra la imagen se usa para
    construir nombres de archivo en el FTP. Un valor con forma de ruta ('/',
    '\\', '..', caracteres de control) se rechaza con 400 antes de guardar nada."""

    name_field = catalog.get("campo_nombre_imagen")

    if not (catalog.get("permite_imagenes") and name_field):
        return

    for key, value in data.items():
        if str(key).upper() != str(name_field).upper():
            continue

        if value is None or value == "":
            continue

        try:
            ftp_service.image_stem(value)
        except UnsafeFtpFilename:
            raise HTTPException(
                status_code=400,
                detail=f"Nombre de archivo no permitido en el campo {key}",
            )


router = APIRouter(
    prefix="/catalogs",
    tags=["Catalogs"],
    dependencies=[Depends(get_current_user)],
)


def field_view(current_user: dict, organization_id: str, catalog_id: str):
    """Nombres de columna tal como los ve quien llama: reales para ADMIN/SUPER_ADMIN, alias para VIEWER/EDITOR (services/field_names.py)."""

    return field_names.names_for(current_user, organization_id, catalog_id, catalog_service.get_catalog_fields)


@router.get("")
def get_catalogs(
    organization_id: str,
    activo: bool = True,
    capture: bool = False,
    current_user: dict = Depends(get_current_user),
):
    context = authorize_organization(current_user, organization_id, Permission.READ)

    catalogs = catalog_service.get_catalogs(
        organization_id,
        activo=activo,
    )

    # VIEWER/EDITOR: el backend excluye los catalogos no asignados; nunca se envian para que el frontend los filtre.
    scope = catalog_scope(current_user, organization_id)

    if scope is not None:
        catalogs = [catalog for catalog in catalogs if catalog.get("catalogo_id") in scope]

    # `capture=true` (listado y alta): anota en que catalogos se puede capturar ahora (rol con captura, catalogo activo y tabla valida). Se calcula ANTES de recortar la metadata fisica.
    ready = None

    if capture:
        ready = catalog_service.catalogs_ready_for_capture(catalogs) if activo and can(context.role, Permission.WRITE_RECORDS) else set()

    # Metadata de infraestructura (proyecto, dataset, tabla fisica, rutas): solo SUPER_ADMIN y el ADMIN de la organizacion; VIEWER/EDITOR no la reciben.
    catalogs = serialize_catalogs(current_user, catalogs)

    # VIEWER/EDITOR: las dos claves que nombran columnas fisicas no viajan en el listado (el detalle y el esquema las entregan con alias).
    if field_names.is_restricted(current_user, organization_id):
        catalogs = [{key: value for key, value in catalog.items() if key not in field_names.CATALOG_FIELD_KEYS} for catalog in catalogs]

    if ready is not None:
        catalogs = [{**catalog, "puede_capturar": catalog.get("catalogo_id") in ready} for catalog in catalogs]

    return {
        "total": len(catalogs),
        "data": catalogs,
    }


@router.get("/{catalog_id}")
def get_catalog(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    catalog = authorize_catalog(current_user, catalog_id, Permission.READ, load_catalog=True).catalog
    names = field_view(current_user, catalog["organizacion_id"], catalog_id)

    return names.catalog_out(serialize_catalog(current_user, catalog))


@router.get("/{catalog_id}/schema")
def get_catalog_schema(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    catalog = authorize_catalog(current_user, catalog_id, Permission.READ, load_catalog=True).catalog

    fields = catalog_service.get_catalog_fields(
        catalog_id
    )

    names = field_view(current_user, catalog["organizacion_id"], catalog_id)

    response = {
        "catalog": names.catalog_out(serialize_catalog(current_user, catalog)),
        # VIEWER recibe solo el esquema minimo para dibujar la tabla (columna, etiqueta, orden, tipo); la configuracion de campos no sale.
        "fields": names.schema_out(serialize_fields(current_user, catalog["organizacion_id"], reference_read.mark_schema_fields(catalog_id, fields))),
    }

    # E2: se anuncia SOLO encendida y solo para el alta normal; apagada, la respuesta es la de siempre.
    if record_idempotency.enabled() and not catalog_vigencia.is_historic(catalog):
        response["capabilities"] = {"idempotent_create": True}

    # E3: se anuncia SOLO encendida y en un catalogo compatible; sin el anuncio la interfaz conserva el alta y la subida por separado.
    if image_operations.available(catalog, fields):
        response.setdefault("capabilities", {})["image_create"] = True

        if image_deferred.accepts_new():
            response["capabilities"]["image_create_deferred"] = True

    # CAT-LOOKUP etapa 4: se anuncia SOLO con la funcion encendida y la metadata migrada; apagada, la respuesta es la de siempre y la interfaz no muestra nada de referencias.
    if reference_read.enabled():
        response.setdefault("capabilities", {})["reference_keys"] = True

    return response


@router.post("/{catalog_id}/create-table")
def create_catalog_table(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG).organization_id

    try:
        result = catalog_service.create_physical_table(
            catalog_id
        )
    except UnmanagedTableError:
        # Intento de adoptar/alterar una tabla que no es de este catalogo.
        audit_service.event(
            current_user,
            AuditAction.CREATE_TABLE_REJECTED_UNMANAGED,
            outcome=Outcome.REJECTED,
            status_code=409,
            organization_id=organization_id,
            catalog_id=catalog_id,
        )
        raise
    except CatalogIntegrityRejection as rejection:
        # Configuracion de imagenes invalida o catalogo de objetivos sin su estructura minima: constancia REJECTED con el codigo estable del motivo.
        audit_integrity_rejection(current_user, AuditAction.CREATE_OR_UPDATE_TABLE, rejection, organization_id, catalog_id, None)
        raise

    audit_service.event(
        current_user,
        AuditAction.CREATE_OR_UPDATE_TABLE,
        organization_id=organization_id,
        catalog_id=catalog_id,
        metadata={"added_columns": result.get("added_columns")},
    )

    return result


@router.post("/{catalog_id}/cancel-pending")
def cancel_pending_changes(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Cancelar cambios pendientes de la tabla fisica. El backend decide con el estado REAL de BigQuery: sin tabla cancela la creacion del catalogo (borrador); con tabla descarta
    solo los campos aun sin columna fisica. Revierte operaciones de campos (MANAGE_FIELDS) y de catalogo (MANAGE_CATALOG), asi que exige ambos permisos."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG).organization_id
    authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS)

    try:
        result = catalog_service.cancel_pending_changes(catalog_id)
    except CatalogIntegrityRejection as rejection:
        audit_integrity_rejection(current_user, AuditAction.CANCEL_PENDING_FIELDS, rejection, organization_id, catalog_id, None)
        raise

    actions = {"catalog_creation_cancelled": AuditAction.CANCEL_CATALOG_CREATION, "pending_fields_discarded": AuditAction.CANCEL_PENDING_FIELDS}
    action = actions.get(result["mode"])

    if action is not None:                       # `nothing_to_cancel` no cambia nada: no se audita
        audit_service.event(
            current_user,
            action,
            organization_id=organization_id,
            catalog_id=catalog_id,
            metadata={"removed_fields": result["removed_fields"], "removed_field_ids": result.get("removed_field_ids", [])},
        )

    return result


@router.get("/{catalog_id}/table-status")
def get_catalog_table_status(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    # Estado de la tabla fisica frente a la definicion de campos: administracion de campos (pantalla Campos y dialogo de borrado). Solo ADMIN y SUPER_ADMIN;
    # VIEWER y EDITOR reciben 403 (no lo necesitan para leer ni capturar registros).
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id

    return catalog_service.table_sync_status(catalog_id)


AUDIT_LIST_LIMIT = 30      # identificadores por evento: la metadata de auditoria se acota (2000 caracteres); `count` conserva el total


def _structure_error_metadata(error) -> dict:
    """Metadata (solo codigos y conteos) de un rechazo de la estructura de campos; nunca valores de formulas, nombres ni SQL."""

    issues = getattr(error, "issues", None)

    if not issues:
        return {}

    return {
        "reason": getattr(error, "code", None),
        "error_count": len(issues),
        "error_codes": sorted({issue.code for issue in issues})[:10],
    }


def _audit_structure_failure(current_user, action, error, organization_id, catalog_id):
    audit_operation_error(
        current_user, action, error,
        organization_id=organization_id, catalog_id=catalog_id, metadata=_structure_error_metadata(error) or None,
    )


# IMPORTANTE: `/fields/batch` (POST) y `/fields/order` (PUT) van ANTES de `/fields/{campo_id}`: una ruta con parametro tambien coincidiria con "order".
@router.post("/{catalog_id}/fields/batch", status_code=201)
def create_catalog_fields_batch(
    catalog_id: str,
    data: Any = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """Crea varios campos en una operacion: todo el lote o nada (ver `catalog_service.create_catalog_fields_batch`). Errores con codigo estable en `detail`."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id

    try:
        result = catalog_service.create_catalog_fields_batch(catalog_id, data)
    except Exception as error:
        _audit_structure_failure(current_user, AuditAction.CREATE_CATALOG_FIELDS_BATCH, error, organization_id, catalog_id)
        raise

    created = [item["campo_id"] for item in result["fields"]]

    audit_service.event(
        current_user,
        AuditAction.CREATE_CATALOG_FIELDS_BATCH,
        organization_id=organization_id,
        catalog_id=catalog_id,
        metadata={
            "batch_id": result["batch_id"],
            "count": result["count"],
            "calculated_count": sum(1 for item in result["fields"] if item["calculado"]),
            "field_ids": created[:AUDIT_LIST_LIMIT],
            "field_ids_truncated": len(created) > AUDIT_LIST_LIMIT,
            "view_status": result["view"]["status"],
        },
    )

    return result


@router.put("/{catalog_id}/fields/order")
def reorder_catalog_fields(
    catalog_id: str,
    data: Any = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """Reordena TODOS los campos activos de una vez, con control de concurrencia optimista (`expected`). Ver `catalog_service.reorder_catalog_fields`."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id

    try:
        result = catalog_service.reorder_catalog_fields(catalog_id, data)
    except Exception as error:
        _audit_structure_failure(current_user, AuditAction.REORDER_CATALOG_FIELDS, error, organization_id, catalog_id)
        raise

    changes = result.pop("audit")

    audit_service.event(
        current_user,
        AuditAction.REORDER_CATALOG_FIELDS,
        organization_id=organization_id,
        catalog_id=catalog_id,
        metadata={
            "count": result["count"],
            "moved": result["moved"],
            "moved_field_ids": changes["moved_ids"][:AUDIT_LIST_LIMIT],
            "from_positions": changes["from_positions"][:AUDIT_LIST_LIMIT],
            "to_positions": changes["to_positions"][:AUDIT_LIST_LIMIT],
            "moved_truncated": len(changes["moved_ids"]) > AUDIT_LIST_LIMIT,
            "view_status": result["view"]["status"],
        },
    )

    return result


@router.put("/{catalog_id}/fields/{campo_id}")
def update_catalog_field(
    catalog_id: str,
    campo_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id

    try:
        result = catalog_service.update_catalog_field(
            catalog_id=catalog_id,
            campo_id=campo_id,
            etiqueta=data["etiqueta"],
            tipo=data.get("tipo"),
            obligatorio=data.get("obligatorio", False),
            orden=data["orden"],
            # Ausente = no cambia; null o dict solo se aceptan en un campo ya calculado (la conversion normal <-> calculado se rechaza).
            calculo=data["calculo"] if "calculo" in data else UNSET,
        )
    except CalculatedFieldRejection as rejection:
        audit_calculated_rejection(current_user, AuditAction.UPDATE_FIELD, rejection, organization_id, catalog_id, campo_id)
        raise
    except CatalogIntegrityRejection as rejection:
        audit_integrity_rejection(current_user, AuditAction.UPDATE_FIELD, rejection, organization_id, catalog_id, campo_id)
        raise

    audit_service.event(
        current_user,
        AuditAction.UPDATE_FIELD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=campo_id,
        metadata=calculated_field_metadata(result),
    )

    return result


@router.put("/{catalog_id}/fields/{campo_id}/description")
def set_catalog_field_description(
    catalog_id: str,
    campo_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """Descripcion funcional del campo (la que ven todos con el icono de informacion). Solo quien administra campos; no modifica la tabla fisica."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id
    result = catalog_service.set_field_description(catalog_id, campo_id, data.get("descripcion"))

    audit_service.event(
        current_user,
        AuditAction.UPDATE_FIELD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=campo_id,
        metadata={"description_changed": True},
    )

    return result


@router.delete("/{catalog_id}/fields/{campo_id}")
def delete_catalog_field(
    catalog_id: str,
    campo_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id

    try:
        result = catalog_service.deactivate_catalog_field(
            catalog_id=catalog_id,
            campo_id=campo_id,
        )
    except CalculatedFieldRejection as rejection:
        audit_calculated_rejection(current_user, AuditAction.DELETE_FIELD, rejection, organization_id, catalog_id, campo_id)
        raise
    except CatalogIntegrityRejection as rejection:
        audit_integrity_rejection(current_user, AuditAction.DELETE_FIELD, rejection, organization_id, catalog_id, campo_id)
        raise

    audit_service.event(
        current_user,
        AuditAction.DELETE_FIELD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=campo_id,
        metadata=calculated_field_metadata(result),
    )

    return result


@router.delete("/{catalog_id}")
def delete_catalog(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG).organization_id

    result = catalog_service.deactivate_catalog(catalog_id)

    audit_service.event(
        current_user,
        AuditAction.DEACTIVATE_CATALOG,
        organization_id=organization_id,
        catalog_id=catalog_id,
    )

    return result


@router.post("/{catalog_id}/reactivate")
def reactivate_catalog(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG).organization_id

    result = catalog_service.reactivate_catalog(catalog_id)

    audit_service.event(
        current_user,
        AuditAction.REACTIVATE_CATALOG,
        organization_id=organization_id,
        catalog_id=catalog_id,
    )

    return result


@router.post("/{catalog_id}/request-deletion")
def request_catalog_deletion(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG).organization_id

    try:
        result = catalog_service.request_permanent_deletion(
            catalog_id, current_user["usuario_id"]       # identidad canonica (la de la auditoria); el email se resuelve al mostrar
        )
    except CatalogIntegrityRejection as rejection:
        # Ya hay una solicitud pendiente: el solicitante original no se reemplaza. Queda constancia del intento.
        audit_integrity_rejection(current_user, AuditAction.REQUEST_DELETE_CATALOG, rejection, organization_id, catalog_id, None)
        raise

    audit_service.event(
        current_user,
        AuditAction.REQUEST_DELETE_CATALOG,
        organization_id=organization_id,
        catalog_id=catalog_id,
    )

    return result


@router.post(
    "/{catalog_id}/approve-deletion",
    dependencies=[Depends(require_super_admin)],
)
def approve_catalog_deletion(
    catalog_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    # Solo `true` JSON borra la tabla; cualquier otra cosa ("true", 1...) la conserva. Ni el proyecto, ni el dataset,
    # ni la tabla, ni la organizacion se toman del cuerpo: se resuelven en el servidor desde catalog_id.
    delete_physical_table = data.get("delete_physical_table", False) is True
    acknowledge_missing_table = data.get("acknowledge_missing_table", False) is True
    trace: list[str] = []

    def audit(action, **details):
        audit_service.event(current_user, AuditAction(action), catalog_id=catalog_id, **details)

    try:
        result = catalog_service.approve_permanent_deletion(
            catalog_id,
            delete_physical_table=delete_physical_table,
            acknowledge_missing_table=acknowledge_missing_table,
            audit=audit,
            trace=trace,
            approver_usuario_id=current_user["usuario_id"],       # el aprobador sale solo de la sesion, nunca del cuerpo
            approver_email=current_user.get("email"),
        )
    except CatalogIntegrityRejection as rejection:
        # Autoaprobacion bloqueada (cuatro ojos) en la validacion: no empezo la fase destructiva, asi que no es DELETE_CATALOG_FAILED.
        audit_integrity_rejection(current_user, AuditAction.APPROVE_DELETE_CATALOG, rejection, None, catalog_id, None)
        raise
    except UnmanagedTableError:
        # El DROP se rechazo: la tabla fisica no es de este catalogo. Queda
        # constancia del intento y no se borro ni la tabla ni el catalogo.
        audit_service.event(
            current_user,
            AuditAction.DROP_TABLE_REJECTED_UNMANAGED,
            outcome=Outcome.REJECTED,
            status_code=409,
            catalog_id=catalog_id,
            metadata={"delete_physical_table": delete_physical_table},
        )
        raise
    except HTTPException as error:
        if trace and trace[-1] != "validar_solicitud":
            # Conflicto con la eliminacion en curso (tabla ausente sin constancia, etc.): visible y reintentable.
            audit_service.event(
                current_user,
                AuditAction.DELETE_CATALOG_FAILED,
                outcome=Outcome.REJECTED,
                status_code=error.status_code,
                catalog_id=catalog_id,
                metadata={"phase": trace[-1]},
            )
        raise
    except Exception:
        # Fallo inesperado (BigQuery...): la metadata queda intacta para reintentar; el cliente recibe el 500 generico (A-10).
        audit_service.event(
            current_user,
            AuditAction.DELETE_CATALOG_FAILED,
            outcome=Outcome.FAILURE,
            status_code=500,
            catalog_id=catalog_id,
            metadata={"phase": trace[-1] if trace else "inicio"},
        )
        raise

    audit_service.event(
        current_user,
        AuditAction.APPROVE_DELETE_CATALOG,
        catalog_id=catalog_id,
        metadata={"delete_physical_table": delete_physical_table, "table_dropped": result["table_dropped"]},
    )

    return result


@router.delete(
    "/{catalog_id}/deletion-request",
    dependencies=[Depends(require_super_admin)],
)
def reject_catalog_deletion(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    result = catalog_service.reject_permanent_deletion(catalog_id)

    audit_service.event(
        current_user,
        AuditAction.REJECT_DELETE_CATALOG,
        catalog_id=catalog_id,
    )

    return result


@router.get("/{catalog_id}/records")
def get_catalog_records(
    catalog_id: str,
    limit: int | None = None,
    offset: int = 0,
    search: str | None = None,
    filters: str | None = None,
    # Catalogo con historial por vigencia: `actual` (por omision, versiones en vigor hoy), `bajas` (la baja vigente de cada entidad) o `todos` (todas las versiones; solo ADMIN y
    # SUPER_ADMIN). Un catalogo normal lo ignora.
    vigencia: str | None = None,
    # Normal con «conservar bajas»: `activos` (por omision), `inactivos` o `todos`.
    estado: str | None = None,
    # Orden por una columna (`asc` o `desc`); sin `orden`, mas recientes primero.
    orden: str | None = None,
    direccion: str = "asc",
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.READ).organization_id

    if vigencia == "todos":
        authorize_catalog(current_user, catalog_id, Permission.VIEW_HISTORY)

    names = field_view(current_user, organization_id, catalog_id)
    parsed_filters = names.filters_in(parse_filters_param(filters))

    try:
        with names.errors():
            page = catalog_service.list_records_page(
                catalog_id,
                limit=limit,
                offset=offset,
                search=search,
                filters=parsed_filters,
                vigencia=vigencia,
                **({"estado": estado} if isinstance(estado, str) else {}),
                **({"orden": names.inn(orden), "direccion": direccion} if isinstance(orden, str) and orden else {}),
            )

        if names.restricted:
            page = {**page, "data": [names.record(item) for item in page["data"]]}

        return page
    except QueryBudgetExceeded:
        audit_query_rejection(current_user, organization_id, catalog_id, "list-records")
        raise


@router.get("/{catalog_id}/records/distinct")
def get_catalog_distinct_values(
    catalog_id: str,
    field: str,
    # Solo campos REFERENCIA: `llave` (por omision) o `presentacion`.
    by: str | None = None,
    estado: str | None = None,
    # Historico: `bajas` para filtrar sobre las bajas vigentes (por omision, el estado actual).
    vigencia: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    """Valores distintos (con conteo) de una columna, para el filtro de cabecera. Debe ir
    ANTES de /records/{registro_id}."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.READ).organization_id

    if vigencia == "todos":
        authorize_catalog(current_user, catalog_id, Permission.VIEW_HISTORY)

    try:
        options = {name: value for name, value in (("by", by), ("estado", estado), ("vigencia", vigencia)) if isinstance(value, str)}
        names = field_view(current_user, organization_id, catalog_id)

        with names.errors():
            return catalog_service.get_distinct_values(catalog_id, names.inn(field), **options)
    except QueryBudgetExceeded:
        audit_query_rejection(current_user, organization_id, catalog_id, "distinct-values")
        raise


@router.get("/{catalog_id}/filter-sets")
def get_filter_sets(catalog_id: str, current_user: dict = Depends(get_current_user)):
    """Predeterminado del catalogo y conjuntos de filtros PROPIOS de quien pregunta. Debe poder usarlos cualquiera que pueda ver los registros."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.READ).organization_id
    names = field_view(current_user, organization_id, catalog_id)

    return names.filter_sets_out(saved_filters.list_sets(catalog_id, current_user["usuario_id"]))


@router.put("/{catalog_id}/filter-sets")
def save_filter_set(catalog_id: str, data: dict = Body(...), current_user: dict = Depends(get_current_user)):
    # Preferencia personal: basta con poder ver los registros; no cambia el catalogo ni lo que ven otros.
    organization_id = authorize_catalog(current_user, catalog_id, Permission.READ).organization_id

    names = field_view(current_user, organization_id, catalog_id)

    with names.errors():
        result = saved_filters.save_personal(
            organization_id, catalog_id, current_user["usuario_id"], data.get("name"), names.definition_in(data.get("definition")), data.get("default", False),
        )

    return names.filter_sets_out(result)


@router.put("/{catalog_id}/filter-default")
def save_catalog_filter_default(catalog_id: str, data: dict = Body(...), current_user: dict = Depends(get_current_user)):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG).organization_id

    result = saved_filters.save_catalog_default(organization_id, catalog_id, current_user["usuario_id"], data.get("definition"))

    audit_service.event(current_user, AuditAction.SAVE_CATALOG_FILTER, organization_id=organization_id, catalog_id=catalog_id)

    return result


@router.delete("/{catalog_id}/filter-sets/{filter_id}")
def delete_filter_set(catalog_id: str, filter_id: str, current_user: dict = Depends(get_current_user)):
    # Solo el dueno puede eliminar su conjunto (el servicio filtra por usuario): basta con poder ver los registros.
    organization_id = authorize_catalog(current_user, catalog_id, Permission.READ).organization_id
    names = field_view(current_user, organization_id, catalog_id)

    return names.filter_sets_out(saved_filters.delete_personal(catalog_id, current_user["usuario_id"], filter_id))


@router.delete("/{catalog_id}/filter-default")
def delete_catalog_filter_default(catalog_id: str, current_user: dict = Depends(get_current_user)):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG).organization_id

    result = saved_filters.delete_catalog_default(catalog_id, current_user["usuario_id"])

    audit_service.event(current_user, AuditAction.DELETE_CATALOG_FILTER, organization_id=organization_id, catalog_id=catalog_id)

    return result


@router.get("/{catalog_id}/last-view")
def get_last_view(catalog_id: str, current_user: dict = Depends(get_current_user)):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.READ).organization_id

    names = field_view(current_user, organization_id, catalog_id)

    return names.filter_sets_out(saved_filters.get_last_view(organization_id, catalog_id, current_user["usuario_id"]))


@router.put("/{catalog_id}/last-view")
def save_last_view(catalog_id: str, data: dict = Body(...), current_user: dict = Depends(get_current_user)):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.READ).organization_id

    names = field_view(current_user, organization_id, catalog_id)

    with names.errors():
        return saved_filters.save_last_view(organization_id, catalog_id, current_user["usuario_id"], names.definition_in(data.get("definition")))


@router.get("/{catalog_id}/export")
def export_catalog_records(
    catalog_id: str,
    format: str = "xlsx",
    columns: str | None = None,
    filters: str | None = None,
    search: str | None = None,
    vigencia: str | None = None,
    estado: str | None = None,
    preset: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    if format not in ("xlsx", "csv"):
        raise HTTPException(
            status_code=400,
            detail="El formato debe ser 'xlsx' o 'csv'",
        )

    catalog = authorize_catalog(current_user, catalog_id, Permission.EXPORT, load_catalog=True).catalog

    # Catalogo con historial por vigencia (H-C): `vigencia` = `actual` (por omision; una fila por entidad vigente hoy), `bajas` (la baja vigente de cada entidad) o `historico`
    # (todas las versiones, con las columnas de vigencia; solo ADMIN y SUPER_ADMIN).
    # Un catalogo normal ignora el parametro, como siempre.
    historic = catalog_vigencia.is_historic(catalog)
    export_mode = None

    if historic:
        if vigencia not in (None, "", "actual", "bajas", "historico"):
            raise catalog_vigencia.TemporalRejection(catalog_vigencia.TEMPORAL_EXPORT_MODE_INVALID)

        export_mode = vigencia or "actual"

        if export_mode == "historico":
            authorize_catalog(current_user, catalog_id, Permission.VIEW_HISTORY)

    fields = catalog_service.get_catalog_fields(catalog_id)
    names = field_view(current_user, catalog["organizacion_id"], catalog_id)
    columns = names.columns_in(columns)

    # Exportacion rapida: SOLO el predeterminado que fijo administracion. Se ignora lo que mande el cliente (filtros, busqueda, columnas e historial).
    quick = isinstance(preset, str) and bool(preset)

    if quick:
        if preset != "default":
            raise HTTPException(status_code=400, detail="preset no valido")

        export_mode = "actual" if historic else None
        columns = None
        definition = (saved_filters.list_sets(catalog_id, current_user["usuario_id"]).get("catalog_default") or {}).get("definition") or {}
        known_fields = {f["nombre_campo"] for f in fields}
        parsed_filters = [item for item in definition.get("filters") or [] if item.get("field") in known_fields]
        search = definition.get("search") or ""
        estado = definition.get("estado") if catalog.get("conserva_bajas") else None
    else:
        parsed_filters = names.filters_in(parse_filters_param(filters))

    if columns:
        requested = {c.strip().upper() for c in columns.split(",") if c.strip()}
        known = {f["nombre_campo"].upper() for f in fields}
        unknown = requested - known

        if unknown:
            raise HTTPException(
                status_code=400,
                detail=names.text(f"Columnas no validas: {', '.join(sorted(unknown))}"),
            )

        # Se respeta el orden del catalogo, no el orden en que se eligieron.
        fields = [f for f in fields if f["nombre_campo"].upper() in requested]

        if not fields:
            raise HTTPException(
                status_code=400,
                detail="Elige al menos una columna para exportar",
            )

    # Exportacion historica: sin las columnas de vigencia las filas de una misma entidad serian indistinguibles. `_vigencia_hasta` es EXCLUSIVA (NULL = sigue vigente): la fecha de baja es hasta - 1 dia.
    # En las bajas basta con su periodo: sin el no se sabria cuando se dio de baja.
    technical = temporal_versions.TECHNICAL_COLUMNS if export_mode == "historico" else ()

    if export_mode == "bajas":
        technical = tuple(name for name in temporal_versions.TECHNICAL_COLUMNS if name.startswith("_vigencia"))

    if technical:
        fields = [*fields, *({"nombre_campo": name, "tipo": "DATE" if name.startswith("_vigencia") else "STRING"} for name in technical)]

    search_term = (search or "").strip()

    # CAT-LOOKUP: el archivo suma presentacion y estado tras cada campo REFERENCIA (tambien cuentan para el maximo de celdas).
    file_fields = reference_read.export_fields(catalog, fields)

    # Normal con «conservar bajas» y estado inactivos o todos: sin las columnas de estado las filas serian indistinguibles.
    if catalog.get("conserva_bajas") and not historic and estado in ("inactivos", "todos"):
        file_fields = [*file_fields, {"nombre_campo": "_activo", "tipo": "BOOL"}, {"nombre_campo": "_fecha_baja", "tipo": "DATE"}]

    with export_slot():
        # A-09: busqueda y filtros se aplican en BigQuery (los mismos que ve el usuario en
        # pantalla) y la consulta pide como maximo MAX_EXPORT_ROWS + 1 filas: si no caben, se
        # rechaza (400) sin haber descargado la tabla. El archivo va en orden de creacion.
        try:
            records = catalog_service.export_records(
                catalog_id,
                search=search_term,
                filters=parsed_filters,
                column_count=len(file_fields),
                field_names=[f["nombre_campo"] for f in fields],
                **({"vigencia": "todos" if export_mode == "historico" else export_mode} if historic else {}),
                **({"estado": estado} if isinstance(estado, str) else {}),
            )
        except (QueryBudgetExceeded, ExportTooLarge) as rejection:
            audit_query_rejection(
                current_user, catalog["organizacion_id"], catalog_id, "export-records",
                reason=type(rejection).__name__,
            )
            raise

        if (parsed_filters or search_term) and not records:
            raise HTTPException(
                status_code=400,
                detail="Ningun registro coincide con la busqueda y los filtros elegidos",
            )

        # VIEWER/EDITOR: el archivo lleva las etiquetas visibles como cabeceras, no los nombres de columna.
        file_fields = names.export_headers(file_fields)

        if format == "csv":
            content = catalog_export_service.build_csv(file_fields, records)
            media_type = "text/csv; charset=utf-8"
        else:
            content = catalog_export_service.build_xlsx(file_fields, records)
            media_type = (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )

    # A-16: salida de datos. Solo conteos y banderas; nunca el contenido ni los valores de filtros/busqueda
    # (pueden llevar datos de clientes).
    audit_service.event(
        current_user,
        AuditAction.EXPORT_RECORDS,
        organization_id=catalog["organizacion_id"],
        catalog_id=catalog_id,
        metadata={
            "row_count": len(records),
            "column_count": len(file_fields),
            "format": format,
            "filters_applied": bool(parsed_filters),
            "search_applied": bool(search_term),
            **({"vigencia": export_mode} if historic else {}),
        },
    )

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="export_{datetime.datetime.now(hermosillo.ZONE).date().isoformat()}.{format}"'
            )
        },
    )


@router.get("/{catalog_id}/records/{registro_id}")
def get_catalog_record(
    catalog_id: str,
    registro_id: str,
    current_user: dict = Depends(get_current_user),
):
    context = authorize_catalog(current_user, catalog_id, Permission.READ)

    record = catalog_service.get_record(
        catalog_id=catalog_id,
        registro_id=registro_id,
    )

    # Historico: sin permiso de historial, una version ya sustituida se responde como si no existiera.
    if not can(context.role, Permission.VIEW_HISTORY) and temporal_service.is_superseded(catalog_id, record):
        raise HTTPException(status_code=404, detail="Registro no encontrado")

    return field_view(current_user, context.organization_id, catalog_id).record(record)


def create_record_with_key(catalog_id: str, data: dict, current_user: dict, organization_id: str, raw_key: str):
    """E2: alta normal con Idempotency-Key. El llamador ya autorizo ESTA peticion (cada envio y cada repeticion pasan por aqui)."""

    key, _ = record_idempotency.parse_key(raw_key)
    operation = record_idempotency.Operation(catalog_id, current_user["usuario_id"], key)
    expected = record_idempotency.content_digest(key, data)

    writes = record_idempotency.enabled()

    if writes:
        # La region ANTES que la identidad: con una region mal configurada no sale ninguna consulta de BigQuery.
        record_idempotency.require_dataset_location(catalog_service.get_catalog(catalog_id))
        record_idempotency.require_identity()
    elif not record_idempotency.recoverable():
        raise record_idempotency.draining_rejection()          # off sin identidad: la clave no se escribe y tampoco hay nada que consultar

    def prepare():
        validate_image_name_value(catalog_service.get_catalog(catalog_id), data)
        insert = catalog_service.prepare_record_insert(catalog_id, data, current_user["usuario_id"], operation.registro_id)
        record_idempotency.require_dataset_location(insert["catalog"])

        def submit(job_id, location):
            config = insert["job_config"]()
            config.labels = {**(config.labels or {}), record_idempotency.FINGERPRINT_LABEL: expected}

            return bigquery_service.client.query(
                insert["query"], job_config=config, job_id=job_id, location=location, project=settings.google_cloud_project, job_retry=None,
            )

        return submit

    # off y drain: no nace ningun job escritor (ni se valida para escribir); solo se responde lo que ya existe.
    outcome = (
        record_idempotency.create(operation, expected, prepare)
        if writes
        else record_idempotency.resolve_without_writing(operation, expected)
    )

    if outcome.state == "in_progress":
        return JSONResponse(
            status_code=202,
            content={"operation": {"state": "in_progress"}},
            headers={"Retry-After": str(record_idempotency.RETRY_AFTER_SECONDS)},
        )

    audit_recovered_create(operation, current_user, organization_id, via="replay" if outcome.replayed else "create")

    return {
        "status": "ok",
        "message": MSG_RECORD_CREATED,
        "registro_id": operation.registro_id,
        "operation": {"state": "succeeded", "replayed": outcome.replayed},
    }


def audit_recovered_create(operation, current_user: dict, organization_id: str, via: str) -> None:
    """UN solo CREATE_RECORD por alta idempotente, lo observe primero el POST, un reenvio o un cierre."""

    audit_service.event_once(
        audit_service.keyed_dedupe(operation.catalog_id, operation.registro_id),
        current_user,
        AuditAction.CREATE_RECORD,
        organization_id=organization_id,
        catalog_id=operation.catalog_id,
        record_id=operation.registro_id,
        metadata={"idempotent_via": via},
    )


def record_operation_status(catalog_id: str, operation_key: str, current_user: dict):
    """Cuerpo de la consulta de estado. El llamador ya autorizo ESTA peticion."""

    require_recoverable_catalog(catalog_id)

    # SOLO LECTURA: no crea jobs ni audita. La vigencia de escritura no limita la consulta; el horizonte del historial si.
    key, verifiable = record_idempotency.parse_recovery_key(operation_key)

    if not verifiable:
        return {"operation": {"state": "unverifiable"}}

    operation = record_idempotency.Operation(catalog_id, current_user["usuario_id"], key)
    state, _ = record_idempotency.lookup(operation)

    if state == "unknown":
        raise record_idempotency.state_unknown()

    result = {"operation": {"state": "in_progress" if state == "closing" else state}}       # un sello en curso es, para el cliente, un envio en curso

    if state == "succeeded":
        result["registro_id"] = operation.registro_id

    return result


def require_recoverable_catalog(catalog_id: str) -> dict:
    catalog = catalog_service.get_catalog(catalog_id)

    if catalog_vigencia.is_historic(catalog) or not record_idempotency.recoverable():
        raise HTTPException(status_code=404, detail="Operacion no disponible")

    return catalog


def close_record_operation(catalog_id: str, operation_key: str, current_user: dict, organization_id: str):
    """Cierre de UN alta del propio usuario. El llamador ya autorizo ESTA peticion."""

    catalog = require_recoverable_catalog(catalog_id)
    key, verifiable = record_idempotency.parse_recovery_key(operation_key)

    if not verifiable:
        raise record_idempotency.unverifiable()

    # El sello solo compite con el escritor en el mismo proyecto, region e identidad; ademas ES el evento de auditoria del cierre, asi que la auditoria debe estar en esa region.
    location = record_idempotency.require_dataset_location(catalog)
    audit_service.require_control_location(location)
    record_idempotency.require_identity()

    operation = record_idempotency.Operation(catalog_id, current_user["usuario_id"], key)
    event = {"organization_id": organization_id, "catalog_id": catalog_id, "record_id": operation.registro_id}
    seal_row = audit_service.seal_row(current_user, operation.seal_event_id, **event)
    state = record_idempotency.close(
        operation,
        record_idempotency.SealStatement(*audit_service.insert_statement(seal_row), confirmed=lambda: emit_archive(seal_row)),
        create_audited=lambda: (catalog_id, operation.registro_id) in audit_service.created_records([operation.registro_id]),
    )

    if state == "in_progress":
        return JSONResponse(
            status_code=202,
            content={"operation": {"state": "in_progress"}},
            headers={"Retry-After": str(record_idempotency.RETRY_AFTER_SECONDS)},
        )

    if state == "succeeded":
        audit_recovered_create(operation, current_user, organization_id, via="close")

        return {"operation": {"state": state}, "registro_id": operation.registro_id}

    if state != "closed":
        # Intentos agotados: no hay sello con exito que lleve el evento. Si algun sello fallo, el cierre no se declara hasta que el evento conste.
        written = audit_service.event_once(operation.digest, current_user, AuditAction.RECORD_OPERATION_CLOSED, **event)

        if state == "exhausted_unaudited" and not (
            written and audit_service.event_present(audit_service.once_event_id(operation.digest, AuditAction.RECORD_OPERATION_CLOSED))
        ):
            raise record_idempotency.state_unknown()

    return {"operation": {"state": "closed"}}


@router.post("/{catalog_id}/record-operations/{operation_key}/close")
def post_close_record_operation(
    catalog_id: str,
    operation_key: str,
    current_user: dict = Depends(get_current_user),
):
    """E2: cierra un alta pendiente del PROPIO usuario (mutacion explicita; mismos permisos que crear). Tambien registra la auditoria de un alta recuperada."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS).organization_id

    return close_record_operation(catalog_id, operation_key, current_user, organization_id)


@router.get("/{catalog_id}/record-operations/{operation_key}")
def get_record_operation(
    catalog_id: str,
    operation_key: str,
    current_user: dict = Depends(get_current_user),
):
    """E2: estado de UN alta del PROPIO usuario (el ambito incluye su id). Solo lee; mismos permisos que crear."""

    authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS)

    return record_operation_status(catalog_id, operation_key, current_user)


@router.get("/{catalog_id}/image-operations/{operation_key}")
def get_image_operation(
    catalog_id: str,
    operation_key: str,
    current_user: dict = Depends(get_current_user),
):
    """E3: estado de UN alta con foto del PROPIO usuario. Solo lee; mismos permisos que crear."""

    authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS)

    if not image_operations.honors():
        return {"operation": {"state": "not_found"}}

    if image_deferred.finishes():
        deferred = image_deferred.status(catalog_id, current_user, operation_key)

        if deferred["operation"]["state"] in ("received", "retryable", "failed"):
            return deferred

    return image_operations.status(catalog_id, current_user, operation_key)


@router.get("/{catalog_id}/image-operations")
def list_image_operations(catalog_id: str, current_user: dict = Depends(get_current_user)):
    """E3.2: envios recibidos y pendientes de la PROPIA persona en este catalogo (recuperacion entre dispositivos)."""

    authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS)

    return image_deferred.list_pending(current_user, catalog_id)


@router.post("/{catalog_id}/image-operations/{operation_key}/resume")
def resume_image_operation(catalog_id: str, operation_key: str, current_user: dict = Depends(get_current_user)):
    """E3.2: reanudacion explicita. Revalida permisos; solo el autor; una sola reanudacion a la vez."""

    authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS)
    authorize_catalog(current_user, catalog_id, Permission.UPLOAD_IMAGE)

    if not image_deferred.finishes():
        return {"operation": {"state": "not_found"}}                    # igual que el estado: con E3 apagado no hay nada que reanudar

    return JSONResponse(status_code=202, content=image_deferred.resume(current_user, catalog_id, operation_key))


@router.get("/{catalog_id}/image-operations/{operation_key}/recover")
def recover_image_operation(catalog_id: str, operation_key: str, current_user: dict = Depends(get_current_user)):
    """E3.2: datos de un envio que espera correccion, para volver a mostrarlos. Solo el autor."""

    authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS)

    if not image_deferred.finishes():
        return {"operation": {"state": "not_found"}}

    return image_deferred.recoverable_data(current_user, catalog_id, operation_key)


@router.get("/{catalog_id}/image-operations/{operation_key}/photo")
def recover_image_operation_photo(catalog_id: str, operation_key: str, current_user: dict = Depends(get_current_user)):
    """E3.2: la foto recibida de un envio recuperable. Solo el autor, con permisos actuales y sin cache."""

    authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS)

    if not image_deferred.finishes():
        return {"operation": {"state": "not_found"}}

    content, extension = image_deferred.recoverable_photo(current_user, catalog_id, operation_key)

    return Response(content=content, media_type="image/webp" if extension == ".webp" else ("image/png" if extension == ".png" else "image/jpeg"),
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/{catalog_id}/records/with-image")
async def create_catalog_record_with_image(
    catalog_id: str,
    background: BackgroundTasks,
    data: str = Form(...),
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias=record_idempotency.HEADER),
    replaces_key: str | None = Header(default=None, alias="Replaces-Key"),
):
    """E3: crea el registro y guarda su foto en UNA operacion. O quedan los dos, o no queda ninguno; repetir con la misma clave nunca crea otro registro."""

    stages = image_deferred.Stages()      # tramos para diagnosticar la recepcion en frio; solo se registran si el alta es diferida

    # En otro hilo: autorizar puede consultar BigQuery y esta ruta no debe detener a las demas peticiones.
    catalog = await run_in_threadpool(lambda: authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS, load_catalog=True).catalog)
    await run_in_threadpool(lambda: authorize_catalog(current_user, catalog_id, Permission.UPLOAD_IMAGE))
    organization_id = catalog["organizacion_id"]
    stages.mark("authorize")
    fields = await run_in_threadpool(catalog_service.get_catalog_fields, catalog_id)
    stages.mark("fields")

    if not (image_operations.honors() and image_operations.compatible(catalog, fields)):
        raise image_operations.Rejection(409, "IMAGE_CREATE_UNAVAILABLE", image_operations.MSG_NOT_COMPATIBLE)

    extension = os.path.splitext(file.filename or "")[1].lower()

    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Formato de imagen no permitido")

    record_idempotency.parse_key(idempotency_key)
    values = parse_json_form("data", data, dict) or {}

    # La imagen se valida y se recodifica ANTES de consultar o escribir nada (A-07).
    raw = await read_upload_limited(file)

    async with processing_slots:
        processed = await run_in_threadpool(process_uploaded_image, raw, extension, getattr(file, "content_type", None))

    stages.mark("image")
    deferred = image_deferred.accepts_new()

    def run():
        names = field_view(current_user, organization_id, catalog_id)

        with names.errors():
            real = names.values_in(values)
            validate_image_name_value(catalog, real)

            if deferred:
                return image_deferred.receive(catalog, fields, real, hashlib.sha256(raw).hexdigest(), processed.data, extension, current_user, idempotency_key, replaces_key, stages)

            return image_operations.create(
                catalog, fields, real, hashlib.sha256(raw).hexdigest(), processed.data, extension, current_user, idempotency_key,
            )

    result = await run_in_threadpool(run)
    background.add_task(image_operations.sweep_if_due)

    if result["state"] == "received":
        return JSONResponse(status_code=202, content={"status": "received", "message": image_deferred.MSG_RECEIVED, "operation": {"state": "received"}}, headers={"Retry-After": "3"}, background=background)

    if result["state"] == "in_progress":
        return JSONResponse(status_code=202, content={"operation": {"state": "in_progress"}}, headers={"Retry-After": "3"}, background=background)

    return {"status": "ok", "message": MSG_RECORD_CREATED, "registro_id": result["registro_id"], "operation": {"state": "succeeded", "replayed": result["replayed"]}}


@router.post("/{catalog_id}/records")
def create_catalog_record(
    catalog_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias=record_idempotency.HEADER),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS).organization_id
    names = field_view(current_user, organization_id, catalog_id)
    data = names.values_in(data)

    with names.errors():
        return create_record_request(catalog_id, data, current_user, organization_id, idempotency_key)


def create_record_request(catalog_id: str, data: dict, current_user: dict, organization_id: str, idempotency_key: str | None):
    """Alta ya autorizada y con los nombres reales de columna."""

    # Catalogo con historial por vigencia: la alta crea una ENTIDAD (version 1) con fecha efectiva opcional (por omision hoy en Hermosillo).
    if catalog_vigencia.is_historic(catalog_service.get_catalog(catalog_id)):
        values = {key: value for key, value in data.items() if key != "fecha_efectiva"}

        try:
            result = temporal_service.create_entity(catalog_id, values, current_user["usuario_id"], data.get("fecha_efectiva"))
        except catalog_vigencia.TemporalRejection as error:
            audit_temporal_rejection(current_user, AuditAction.ENTITY_CREATED, error, organization_id, catalog_id)
            raise

        audit_temporal_success(current_user, AuditAction.ENTITY_CREATED, result, organization_id, catalog_id)

        return result

    if image_operations.enabled():
        image_operations.assert_created_with_image(catalog_service.get_catalog(catalog_id), catalog_service.get_catalog_fields(catalog_id), data)

    # E2: solo el alta NORMAL (el historico ya evita altas duplicadas con su clave de negocio). En CUALQUIER modo una clave de nuestro formato sigue el protocolo o no se escribe; apagada, otra
    # cabecera se ignora como siempre.
    if idempotency_key is not None and (record_idempotency.honors() or record_idempotency.looks_like_key(idempotency_key)):
        return create_record_with_key(catalog_id, data, current_user, organization_id, idempotency_key)

    if record_idempotency.enabled():
        raise record_idempotency.key_required()

    if record_idempotency.recoverable():
        logger.info("idempotency_keyless_create mode=%s", record_idempotency.mode())           # sin valores ni ids: mide clientes que `on` rechazaria

    # El valor que nombra la imagen alimenta nombres de archivo en el FTP.
    validate_image_name_value(
        catalog_service.get_catalog(catalog_id), data
    )

    result = catalog_service.create_record(
        catalog_id=catalog_id,
        data=data,
        user=current_user["usuario_id"],                 # el actor sale SOLO del usuario autenticado, nunca del cuerpo
    )

    audit_service.event(
        current_user,
        AuditAction.CREATE_RECORD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        record_id=result.get("registro_id"),
    )

    return result


@router.put("/{catalog_id}/records/{registro_id}")
def update_catalog_record(
    catalog_id: str,
    registro_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    catalog = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS, load_catalog=True).catalog
    names = field_view(current_user, catalog["organizacion_id"], catalog_id)
    data = names.values_in(data)          # de aqui en adelante, nombres reales de columna

    # Catalogo con historial por vigencia: esto es una CORRECCION en sitio de campos no versionados de UNA version (no crea version). Corregir una version CERRADA exige MANAGE_CATALOG;
    # cambiar un campo versionado exige una nueva vigencia (409 TEMPORAL_VERSION_REQUIRED).
    if catalog_vigencia.is_historic(catalog):
        try:
            with names.errors():
                classified = temporal_service.classify_correction(catalog_id, registro_id, data)

                if classified["closed"]:
                    authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG)

                result = temporal_service.correct(
                    catalog_id, registro_id, data, current_user["usuario_id"], classified,
                    before_overwrite=lambda changes, metadata: record_overwritten_values(
                        current_user, AuditAction.VERSION_CORRECTED, catalog["organizacion_id"], catalog_id, registro_id, changes, metadata,
                    ),
                )
        except catalog_vigencia.TemporalRejection as error:
            audit_temporal_rejection(current_user, AuditAction.VERSION_CORRECTED, error, catalog["organizacion_id"], catalog_id)
            raise

        if result.get("changed_fields"):
            action = AuditAction.VERSION_CREATED if result.get("new_version") else AuditAction.VERSION_CORRECTED
            audit_temporal_success(current_user, action, result, catalog["organizacion_id"], catalog_id)

        if names.restricted and "changed_fields" in result:
            result = {**result, "changed_fields": names.out_list(result["changed_fields"])}

        return result

    organization = catalog_service.get_organization(
        catalog["organizacion_id"]
    )

    current_record = catalog_service.get_record(
        catalog_id=catalog_id,
        registro_id=registro_id,
    )

    name_field = catalog.get(
        "campo_nombre_imagen"
    )

    image_fields = [
        field["nombre_campo"]
        for field in catalog_service.get_catalog_fields(
            catalog_id
        )
        if field["tipo"].upper() == "IMAGEN"
    ]

    old_name_value = (
        current_record.get(name_field)
        if name_field
        else None
    )

    new_name_value = (
        data.get(name_field)
        if name_field
        else None
    )

    # El valor que nombra la imagen alimenta nombres de archivo en el FTP: un
    # valor con forma de ruta se rechaza antes de escribir nada.
    with names.errors():
        validate_image_name_value(catalog, data)

    # Plan de renombrado de fotos. TODO se valida ANTES de tocar BigQuery o el
    # FTP: un valor malicioso termina en 400 sin ninguna llamada al FTP.
    rename_plan = []
    relink_plan = []
    folder = None

    if (
        name_field
        and old_name_value
        and new_name_value
        and str(old_name_value) != str(new_name_value)
        and image_fields
        and (catalog["ruta_imagenes"] or organization["ruta_ftp_base"])
    ):
        try:
            folder = images_folder(organization, catalog)
        except UnsafeFtpPath:
            raise HTTPException(
                status_code=400,
                detail="Ruta de imagen no permitida",
            )

        for image_field in image_fields:
            old_filename = current_record.get(
                image_field
            )

            if not old_filename:
                continue

            try:
                old_filename = ftp_service.safe_filename(
                    str(old_filename)
                )
            except UnsafeFtpFilename:
                # Valor guardado que no es un nombre valido: nunca se envia al FTP.
                continue

            # Foto enlazada por nombre (el campo trae el propio archivo, que otras filas pueden compartir): no se renombra nada en el
            # almacenamiento; la fila pasa a apuntar al archivo que ahora indica.
            if old_filename == str(old_name_value).strip():
                try:
                    relink_plan.append((image_field, ftp_service.safe_filename(str(new_name_value).strip())))
                except UnsafeFtpFilename:
                    raise HTTPException(
                        status_code=400,
                        detail="Este registro usa la foto por su nombre: escribe el nombre del archivo, con su extensión (por ejemplo FOTO.png)",
                    )

                continue

            # Misma regla que la subida (ftp_service.image_filename); la
            # extension sale del nombre actual, ya validado.
            try:
                new_filename = ftp_service.image_filename(
                    new_name_value,
                    os.path.splitext(old_filename)[1],
                )
            except UnsafeFtpFilename:
                raise HTTPException(
                    status_code=400,
                    detail="Nombre de archivo no permitido",
                )

            if new_filename != old_filename:
                rename_plan.append(
                    (image_field, old_filename, new_filename)
                )

    # E3: el nombre nuevo se comprueba y se reserva ANTES de guardar los datos; si esta ocupado no se guarda nada.
    rename_operation = None

    if rename_plan and image_operations.available(catalog, [{"tipo": "IMAGEN"} for _ in image_fields]):
        rename_operation = image_operations.begin_rename(catalog, folder, registro_id, *rename_plan[0], current_user)
        rename_plan = []
    else:
        for _, _, new_filename in rename_plan:
            image_operations.assert_name_not_reserved(folder, new_filename)

    try:
        with names.errors():
            result = catalog_service.update_record(
                catalog_id=catalog_id,
                registro_id=registro_id,
                data=data,
                user=current_user["usuario_id"],
                current_record=current_record,
            )
    except HTTPException:
        if rename_operation is not None:
            image_operations.cancel_rename(rename_operation)          # rechazo: no se guardo nada. Un fallo sin respuesta clara lo resuelve la limpieza mirando el registro

        raise

    # A-16: UN evento por actualizacion con los NOMBRES de los campos cambiados; no se guardan ni los valores
    # anteriores ni los nuevos (son datos de negocio/clientes).
    changed_fields = [
        field_name
        for field_name, new_value in data.items()
        if str(current_record.get(field_name)) != str(new_value)
    ]

    if changed_fields:
        audit_service.event(
            current_user,
            AuditAction.UPDATE_RECORD,
            organization_id=catalog["organizacion_id"],
            catalog_id=catalog_id,
            record_id=registro_id,
            field=", ".join(changed_fields),
            metadata={"changed_fields": changed_fields},
        )

    if rename_operation is not None and image_operations.finish_rename(rename_operation, current_user["usuario_id"]) == "pending":
        result = {**result, "image_rename": "pending"}                # los datos ya estan guardados; el cambio de nombre se completa despues

    for image_field, new_filename in relink_plan:
        catalog_service.update_image_filename(
            catalog_id=catalog_id,
            registro_id=registro_id,
            field_name=image_field,
            filename=new_filename,
            user=current_user["usuario_id"],
        )

    for image_field, old_filename, new_filename in rename_plan:
        try:
            renamed = ftp_service.rename_file(
                folder,
                old_filename,
                new_filename,
            )

            if renamed:
                catalog_service.update_image_filename(
                    catalog_id=catalog_id,
                    registro_id=registro_id,
                    field_name=image_field,
                    filename=new_filename,
                    user=current_user["usuario_id"],         # el renombrado no debe pisar con otro actor el que acaba de dejar update_record
                )

        except FileExistsError:
            raise HTTPException(
                status_code=409,
                detail=f"Ya existe el archivo {new_filename}",
            )

        except UnsafeFtpValue:
            raise HTTPException(
                status_code=400,
                detail="Nombre de archivo no permitido",
            )

    return result
@router.post("")
def create_catalog(
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    authorize_organization(current_user, data["organizacion_id"], Permission.MANAGE_CATALOG)

    try:
        result = catalog_service.create_catalog(
            organization_id=data["organizacion_id"],
            nombre=data["nombre"],
            descripcion=data.get("descripcion", ""),
            tabla_bigquery=data["tabla_bigquery"],
            permite_imagenes=data.get(
                "permite_imagenes",
                False,
            ),
            campo_nombre_imagen=data.get(
                "campo_nombre_imagen"
            ),
            # Solo el NOMBRE de la carpeta (nunca una ruta): el backend arma la ruta dentro de la carpeta FTP de la organizacion.
            carpeta_imagenes=data.get("carpeta_imagenes"),
            # Tipo de catalogo (`normal` | `objetivos`): ausente = normal. Se valida en el servicio, antes de escribir nada; despues de crear el catalogo es inmutable (v1).
            tipo_catalogo=data.get("tipo_catalogo"),
            # Modo de vigencia (`actual` | `historico`): ausente = actual. Ortogonal al tipo; inmutable tras crear el catalogo.
            modo_vigencia=data.get("modo_vigencia"),
            # Conservar registros dados de baja (solo normales; irreversible).
            **({"conserva_bajas": data["conserva_bajas"]} if data.get("conserva_bajas") is not None else {}),
            **({"historico_auto": data["historico_auto"]} if data.get("historico_auto") is not None else {}),
            # Dataset destino (opcional; ausente = default de la organizacion). Nunca se envia el proyecto. Inmutable despues de crear (D8).
            dataset_bigquery=data.get("dataset_bigquery"),
            user=current_user["usuario_id"],
        )
    except (CatalogDatasetRejection, catalog_vigencia.TemporalRejection) as error:
        # Rechazo por dataset o por modo de vigencia: constancia REJECTED con el codigo estable (sin listas de datasets ni mensajes de BigQuery).
        audit_operation_error(
            current_user, AuditAction.CREATE_CATALOG, error, organization_id=data["organizacion_id"],
            metadata={"code": error.code, "tipo_catalogo": data.get("tipo_catalogo")},
        )
        raise

    audit_service.event(
        current_user,
        AuditAction.CREATE_CATALOG,
        organization_id=data["organizacion_id"],
        catalog_id=result.get("catalogo_id"),
        after=data["nombre"],
        metadata={
            "tipo_catalogo": result.get("tipo_catalogo"),
            "modo_vigencia": result.get("modo_vigencia"),
            # Claves "project"/"dataset": el saneador de auditoria descarta cualquier clave que contenga "query" (p. ej. "..._bigquery").
            "project": result.get("proyecto_bigquery"),
            "dataset": result.get("dataset_bigquery"),
        },
    )

    # La infraestructura (proyecto/dataset) queda en la auditoria; la respuesta no la repite.
    return {key: value for key, value in result.items() if key not in ("proyecto_bigquery", "dataset_bigquery")}


@router.get("/{catalog_id}/import-template")
def download_import_template(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    catalog = authorize_catalog(current_user, catalog_id, Permission.IMPORT_RECORDS, load_catalog=True).catalog

    fields = catalog_service.get_catalog_fields(catalog_id)

    # VIEWER/EDITOR: plantilla con las etiquetas visibles (la importacion acepta nombre o etiqueta).
    if field_names.is_restricted(current_user, catalog.get("organizacion_id")):
        labels = {field["nombre_campo"]: field["etiqueta"] for field in fields}
        catalog = {**catalog, "campo_nombre_imagen": labels.get(catalog.get("campo_nombre_imagen"), catalog.get("campo_nombre_imagen"))}
        fields = [{**field, "nombre_campo": field["etiqueta"]} for field in fields]

    return Response(
        content=catalog_import_service.build_template(catalog, fields),
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="plantilla.xlsx"'
        },
    )


def sync_import_options(names, on_duplicate, columna_baja, bajas_ausentes) -> dict:
    """Opciones de «actualizar con el archivo»; vacio para las demas importaciones (tambien en una llamada directa sin Form)."""

    if on_duplicate != "sync":
        return {}

    absent = bajas_ausentes if isinstance(bajas_ausentes, str) else ""

    return {
        "leave_column": columna_baja if isinstance(columna_baja, int) else None,
        "close_absent": names.inn(absent) if absent not in ("", "*") else absent,
    }


@router.post("/{catalog_id}/import-records")
async def import_records_into_catalog(
    catalog_id: str,
    file: UploadFile = File(...),
    key_fields: str | None = Form(None),
    on_duplicate: str = Form("skip"),
    current_user: dict = Depends(get_current_user),
    fecha_efectiva: str | None = Form(None),
    # Importador avanzado: {nombre_campo: indice de columna | null}. Sin este campo, las cabeceras deben coincidir con el catalogo.
    mapping: str | None = Form(None),
    # MOT-03: zona de las fechas SIN desfase del archivo ("America/Hermosillo" | "UTC"); solo hace falta si el archivo no la acredita.
    zona_origen: str | None = Form(None),
    # Actualizar un historico con el archivo (on_duplicate=sync): columna con la fecha de baja y campo que limita las bajas de quien no viene ("*" = todos).
    columna_baja: int | None = Form(None),
    bajas_ausentes: str | None = Form(None),
):
    organization_id = None
    parsed_key_fields: list = []
    fecha_efectiva = fecha_efectiva if isinstance(fecha_efectiva, str) else None          # llamada directa sin Form: el valor por omision no es texto

    try:
        organization_id = authorize_catalog(current_user, catalog_id, Permission.IMPORT_RECORDS).organization_id

        parsed_key_fields = parse_json_form("key_fields", key_fields, list)

        if not all(isinstance(key, str) for key in parsed_key_fields):
            raise HTTPException(status_code=400, detail="Parámetro key_fields no válido")

        parsed_mapping = parse_json_form("mapping", mapping if isinstance(mapping, str) else None, dict) or None
        names = field_view(current_user, organization_id, catalog_id)
        parsed_key_fields = names.in_list(parsed_key_fields)
        parsed_mapping = names.values_in(parsed_mapping)
        sync_options = sync_import_options(names, on_duplicate, columna_baja, bajas_ausentes)

        # A-08: lectura por bloques con limite (413); no se vuelve a confiar en un preview previo:
        # el archivo recibido aqui se valida de nuevo (parse_file) con los mismos controles.
        content = await read_import_upload(file)

        async with _import_slots:
            with names.errors(), import_config.visible_names_only(names.restricted):
                result = await run_in_threadpool(
                    catalog_import_service.import_records_into_catalog,
                catalog_id=catalog_id,
                filename=file.filename or "",
                content=content,
                user=current_user["usuario_id"],
                key_fields=parsed_key_fields,
                on_duplicate=on_duplicate,
                **({"effective_date": fecha_efectiva} if fecha_efectiva not in (None, "") else {}),
                **({"mapping": parsed_mapping} if parsed_mapping is not None else {}),
                **({"source_zone": zona_origen} if isinstance(zona_origen, str) and zona_origen else {}),
                **sync_options,
            )
    except Exception as error:
        # A-16: constancia del rechazo/fallo de la importacion (un solo evento; sin contenido del archivo).
        audit_operation_error(
            current_user, AuditAction.IMPORT_RECORDS, error,
            organization_id=organization_id, catalog_id=catalog_id,
            metadata={"on_duplicate": on_duplicate, **({"effective_date": fecha_efectiva} if fecha_efectiva else {})},
        )
        raise

    # A-16: UN evento resumen por importacion (nunca uno por fila).
    audit_service.event(
        current_user,
        AuditAction.IMPORT_RECORDS,
        organization_id=organization_id,
        catalog_id=catalog_id,
        metadata={
            "inserted": result["registros_insertados"],
            "updated": result["registros_actualizados"],
            "duplicates_skipped": result["duplicados_omitidos"],
            "rejected_rows": result["filas_omitidas"],
            "key_fields": parsed_key_fields,
            "on_duplicate": on_duplicate,
            **({"effective_date": result["fecha_efectiva"], "mode": result["modo_vigencia"]} if result.get("modo_vigencia") else {}),
            **({"sync": result["sincronizacion"]["cuentas"]} if result.get("sincronizacion") else {}),
        },
    )

    return names.strings(result) if names.restricted else result


@router.post("/{catalog_id}/import-preview")
async def preview_records_import(
    catalog_id: str,
    file: UploadFile = File(...),
    key_fields: str | None = Form(None),
    on_duplicate: str = Form("skip"),
    fecha_efectiva: str | None = Form(None),
    mapping: str | None = Form(None),
    current_user: dict = Depends(get_current_user),
    # MOT-03: zona de las fechas SIN desfase del archivo ("America/Hermosillo" | "UTC"); solo hace falta si el archivo no la acredita.
    zona_origen: str | None = Form(None),
    columna_baja: int | None = Form(None),
    bajas_ausentes: str | None = Form(None),
):
    """Vista previa de la importacion a un catalogo existente. Mismos permisos y validaciones que importar; no escribe nada (ni auditoria)."""

    organization_id = authorize_catalog(current_user, catalog_id, Permission.IMPORT_RECORDS).organization_id
    names = field_view(current_user, organization_id, catalog_id)

    parsed_key_fields = parse_json_form("key_fields", key_fields if isinstance(key_fields, str) else None, list) or []

    if not all(isinstance(key, str) for key in parsed_key_fields):
        raise HTTPException(status_code=400, detail="Parámetro key_fields no válido")

    # Sin `mapping` es el primer paso (solo analisis): no debe confundirse con un mapeo vacio.
    parsed_mapping = parse_json_form("mapping", mapping, dict) if isinstance(mapping, str) and mapping else None
    content = await read_import_upload(file)

    async with _import_slots:
        with names.errors(), import_config.visible_names_only(names.restricted):
            preview = await run_in_threadpool(
                catalog_import_service.preview_records,
                catalog_id=catalog_id,
                filename=file.filename or "",
                content=content,
                user=current_user["usuario_id"],
                mapping=names.values_in(parsed_mapping),
                key_fields=names.in_list(parsed_key_fields),
                on_duplicate=on_duplicate if isinstance(on_duplicate, str) else "skip",
                effective_date=fecha_efectiva if isinstance(fecha_efectiva, str) else None,
                **({"source_zone": zona_origen} if isinstance(zona_origen, str) and zona_origen else {}),
                **sync_import_options(names, on_duplicate, columna_baja, bajas_ausentes),
            )

    return names.import_preview_out(preview)


@router.post("/preview-file")
async def preview_catalog_file(
    organization_id: str = Form(...),
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    columns: str | None = Form(None),
    # MOT-03: zona de las fechas SIN desfase del archivo ("America/Hermosillo" | "UTC"); solo hace falta si el archivo no la acredita.
    zona_origen: str | None = Form(None),
):
    # A-08: parsear un archivo es costoso; no basta con estar autenticado. La organizacion
    # viene en el request pero el permiso se comprueba aqui, en el backend (VIEWER, otra
    # organizacion o sin rol -> 403; SUPER_ADMIN pasa).
    authorize_organization(current_user, organization_id, Permission.IMPORT_RECORDS)

    parsed_columns = parse_json_form("columns", columns if isinstance(columns, str) else None, list) or None
    content = await read_import_upload(file)

    async with _import_slots:
        return await run_in_threadpool(
            catalog_import_service.preview_file,
            filename=file.filename or "",
            content=content,
            columns=parsed_columns,
            **({"source_zone": zona_origen} if isinstance(zona_origen, str) and zona_origen else {}),
        )


@router.post("/import-file")
async def import_catalog_from_file(
    organization_id: str = Form(...),
    nombre: str = Form(...),
    descripcion: str = Form(""),
    tabla_bigquery: str = Form(...),
    permite_imagenes: bool = Form(False),
    campo_nombre_imagen: str | None = Form(None),
    carpeta_imagenes: str | None = Form(None),
    field_types: str | None = Form(None),
    # Crear desde archivo es solo catalogo `normal` (v1): cualquier otro valor se rechaza de forma explicita, no se ignora en silencio.
    tipo_catalogo: str | None = Form(None),
    # Dataset destino (opcional; vacio = default de la organizacion). MISMO resolver que POST /catalogs; el proyecto nunca se envia.
    dataset_bigquery: str | None = Form(None),
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    # Importador avanzado: columnas elegidas, en orden, con nombre y tipo. Sin este campo, todas las columnas del archivo.
    columns: str | None = Form(None),
    # MOT-03: zona de las fechas SIN desfase del archivo ("America/Hermosillo" | "UTC"); solo hace falta si el archivo no la acredita.
    zona_origen: str | None = Form(None),
    # Solo al crear: varias filas pueden usar la misma foto (FOTO se llena con la columna que nombra la imagen).
    fotos_compartidas: bool = Form(False),
):
    try:
        authorize_organization(current_user, organization_id, Permission.IMPORT_FILE)

        catalog_type.validate_import_type(tipo_catalogo or None)

        parsed_field_types = parse_json_form("field_types", field_types, dict)

        parsed_columns = parse_json_form("columns", columns if isinstance(columns, str) else None, list) or None

        content = await read_import_upload(file)

        async with _import_slots:
            result = await run_in_threadpool(
                catalog_import_service.import_from_file,
                organization_id=organization_id,
                nombre=nombre,
                descripcion=descripcion,
                tabla_bigquery=tabla_bigquery,
                permite_imagenes=permite_imagenes,
                campo_nombre_imagen=campo_nombre_imagen or None,
                filename=file.filename or "",
                content=content,
                user=current_user["usuario_id"],
                field_types=parsed_field_types,
                carpeta_imagenes=carpeta_imagenes,
                dataset_bigquery=dataset_bigquery or None,
                **({"columns": parsed_columns} if parsed_columns is not None else {}),
                **({"source_zone": zona_origen} if isinstance(zona_origen, str) and zona_origen else {}),
                **({"fotos_compartidas": True} if fotos_compartidas is True else {}),
            )
    except Exception as error:
        dataset_context = {"metadata": {"code": error.code}} if isinstance(error, CatalogDatasetRejection) else {}
        audit_operation_error(
            current_user, AuditAction.IMPORT_CATALOG_FROM_FILE, error, organization_id=organization_id, **dataset_context,
        )
        raise

    audit_service.event(
        current_user,
        AuditAction.IMPORT_CATALOG_FROM_FILE,
        organization_id=organization_id,
        catalog_id=result["catalogo_id"],
        metadata={
            "fields_created": len(result["campos_creados"]),
            "inserted": result["registros_insertados"],
            "row_errors": len(result.get("errores", [])),
        },
    )

    return result


@router.post("/{catalog_id}/fields")
def create_catalog_field(
    catalog_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id

    try:
        result = catalog_service.create_catalog_field(
            catalog_id=catalog_id,
            nombre_campo=data["nombre_campo"],
            etiqueta=data["etiqueta"],
            # En un campo calculado el tipo es opcional (lo decide la formula; si viene y la contradice, 400).
            tipo=data.get("tipo"),
            obligatorio=data.get(
                "obligatorio",
                False,
            ),
            orden=data["orden"],
            calculo=data.get("calculo"),
            # CAT-LOOKUP etapa 2: contrato backend de un campo REFERENCIA (sin interfaz; con el interruptor apagado se rechaza 404 REFERENCE_KEYS_DISABLED).
            referencia=data.get("referencia"),
            actor=current_user,
        )
    except CalculatedFieldRejection as rejection:
        audit_calculated_rejection(current_user, AuditAction.CREATE_FIELD, rejection, organization_id, catalog_id, data.get("nombre_campo"))
        raise

    audit_service.event(
        current_user,
        AuditAction.CREATE_FIELD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=data["nombre_campo"],
        metadata={**(calculated_field_metadata(result) or {}), **({"referencia_origen": result["referencia"]["catalogo_id"]} if result.get("referencia") else {})} or None,
    )

    return result

@router.delete("/{catalog_id}/records/{registro_id}")
def delete_catalog_record(
    catalog_id: str,
    registro_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Eliminar un registro (A-28): BigQuery PRIMERO, la imagen despues y a una papelera.

    1. Las imagenes se resuelven en el servidor desde el registro real (catalog_id + registro_id).
    2. Se registra la intencion de limpieza en BigQuery (aun no se toca el FTPS).
    3. DELETE del registro. Si falla: se cancela la intencion y la imagen queda exactamente donde estaba.
    4. Solo con el registro ya eliminado se confirma la limpieza y se MUEVE cada imagen a la papelera (nunca se borra).
       Si el FTPS falla, la imagen sigue en su sitio y la limpieza queda PENDIENTE de forma durable (se reintenta).
    """

    catalog = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS, load_catalog=True).catalog

    # Con «conservar bajas» es una baja logica: el registro y sus imagenes se conservan.
    if catalog.get("conserva_bajas") and not catalog_vigencia.is_historic(catalog):
        result = catalog_service.deactivate_record(catalog_id, registro_id, current_user["usuario_id"])
        audit_service.event(current_user, AuditAction.DEACTIVATE_RECORD, organization_id=catalog["organizacion_id"], catalog_id=catalog_id, record_id=registro_id)

        return result

    organization = catalog_service.get_organization(
        catalog["organizacion_id"]
    )

    refs, rejected_images = image_cleanup_service.collect(catalog, organization, registro_id)

    if refs:
        # Falla de forma segura (500 generico) ANTES de borrar nada si no se puede dejar constancia durable.
        image_cleanup_service.register_intent(refs)

    try:
        result = catalog_service.delete_record(
            catalog_id=catalog_id,
            registro_id=registro_id,
        )
    except Exception:
        if refs:
            try:
                image_cleanup_service.cancel(refs)
            except Exception:
                logger.exception("No se pudo cancelar la limpieza de imagenes del registro %s", registro_id)

        raise

    outcomes = {}

    if refs:
        try:
            image_cleanup_service.confirm_deleted(refs)
            outcomes = image_cleanup_service.process_all(refs)
        except Exception:
            # El registro ya se elimino; la limpieza queda en BigQuery y la reconcilia el reintento.
            logger.exception("No se pudo confirmar la limpieza de imagenes del registro %s", registro_id)
            emit_error(route="/catalogs/{catalog_id}/records/{registro_id}", method="DELETE")

    by_name = {ref["archivo"]: outcomes.get(ref["cleanup_id"], "PENDING") for ref in refs}
    deleted_images = [name for name, state in by_name.items() if state == "COMPLETED"]
    missing_images = [name for name, state in by_name.items() if state == "MISSING"]
    shared_images = [name for name, state in by_name.items() if state == "SKIPPED_SHARED"]
    pending_images = [name for name, state in by_name.items() if state in ("PENDING", "FAILED")]

    for name in deleted_images:
        audit_service.event(current_user, AuditAction.IMAGE_TRASHED, organization_id=catalog["organizacion_id"],
                            catalog_id=catalog_id, record_id=registro_id)

    for name in pending_images:
        audit_service.event(current_user, AuditAction.IMAGE_TRASH_PENDING, outcome=Outcome.FAILURE,
                            organization_id=catalog["organizacion_id"], catalog_id=catalog_id, record_id=registro_id)

    audit_service.event(
        current_user,
        AuditAction.DELETE_RECORD,
        organization_id=catalog["organizacion_id"],
        catalog_id=catalog_id,
        record_id=registro_id,
        metadata={
            "trashed_images": len(deleted_images),
            "missing_images": len(missing_images),
            "shared_images": len(shared_images),
            "pending_images": len(pending_images),
            "rejected_images": len(rejected_images),
        },
    )

    return {
        **result,
        # `deleted_images` conserva su nombre por compatibilidad: ahora son las imagenes MOVIDAS a la papelera.
        "deleted_images": deleted_images,
        "missing_images": missing_images,
        "shared_images": shared_images,
        "pending_images": pending_images,
        "rejected_images": rejected_images,
    }


@router.post("/{catalog_id}/records/{registro_id}/reactivate")
def reactivate_catalog_record(
    catalog_id: str,
    registro_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Reactiva un registro dado de baja. Exclusivo de ADMIN y SUPER_ADMIN (rol efectivo): WRITE_RECORDS no basta."""

    catalog = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG, load_catalog=True).catalog
    reference_guard.assert_reactivation_allowed(current_user, catalog["organizacion_id"])

    # Reactivar borra la fecha de baja de la fila: se registra antes (sin constancia no se reactiva).
    current = catalog_service.get_record(catalog_id=catalog_id, registro_id=registro_id) if catalog.get("conserva_bajas") else {}

    if current.get("_activo") is False:
        record_overwritten_values(current_user, AuditAction.REACTIVATE_RECORD, catalog["organizacion_id"], catalog_id, registro_id, [("_fecha_baja", current.get("_fecha_baja"), None)])

    result = catalog_service.reactivate_record(catalog_id, registro_id, current_user["usuario_id"])
    audit_service.event(current_user, AuditAction.REACTIVATE_RECORD, organization_id=catalog["organizacion_id"], catalog_id=catalog_id, record_id=registro_id)

    return result


# --- Historial por vigencia (H-B; ver docs/catalog-vigencia.md) ------------------------------------------------------------------------------------------------------
# Las operaciones de historial usan WRITE_RECORDS (alta, nueva vigencia, baja, reingreso); la configuracion de vigencia, MANAGE_FIELDS; la correccion de una version CERRADA, MANAGE_CATALOG.
# Toda operacion que modifica una entidad lleva `expected_version` (concurrencia optimista): una version obsoleta es un 409 funcional (TEMPORAL_VERSION_CONFLICT) que no se reintenta.


@router.get("/{catalog_id}/entities/{entidad_id}/history")
def get_entity_history(
    catalog_id: str,
    entidad_id: str,
    current_user: dict = Depends(get_current_user),
):
    context = authorize_catalog(current_user, catalog_id, Permission.READ)

    # Sin permiso de historial solo se entrega la situacion actual (en vigor, programada o la baja vigente), que es lo que necesitan las operaciones del registro.
    result = temporal_service.history(catalog_id, entidad_id, full=can(context.role, Permission.VIEW_HISTORY))
    names = field_view(current_user, context.organization_id, catalog_id)

    if names.restricted:
        result = {**result, "versiones": [{**version, "valores": names.record(version.get("valores"))} for version in result.get("versiones") or []]}

    return result


@router.post("/{catalog_id}/entities/{entidad_id}/versions")
def create_entity_version(
    catalog_id: str,
    entidad_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS).organization_id

    names = field_view(current_user, organization_id, catalog_id)

    try:
        with names.errors():
            result = temporal_service.change(
                catalog_id, entidad_id, names.values_in(data.get("values") or {}), data.get("fecha_efectiva"), data.get("expected_version"), current_user["usuario_id"],
            )
    except catalog_vigencia.TemporalRejection as error:
        audit_temporal_rejection(current_user, AuditAction.VERSION_CREATED, error, organization_id, catalog_id, entidad_id)
        raise

    audit_temporal_success(current_user, AuditAction.VERSION_CREATED, result, organization_id, catalog_id)

    if names.restricted and "changed_fields" in result:
        result = {**result, "changed_fields": names.out_list(result["changed_fields"])}

    return result


@router.post("/{catalog_id}/entities/{entidad_id}/close")
def close_entity(
    catalog_id: str,
    entidad_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS).organization_id

    try:
        result = temporal_service.close(catalog_id, entidad_id, data.get("fecha_baja"), data.get("expected_version"), current_user["usuario_id"])
    except catalog_vigencia.TemporalRejection as error:
        audit_temporal_rejection(current_user, AuditAction.VERSION_CLOSED, error, organization_id, catalog_id, entidad_id)
        raise

    audit_temporal_success(current_user, AuditAction.VERSION_CLOSED, result, organization_id, catalog_id)

    return result


@router.post("/{catalog_id}/entities/{entidad_id}/reactivate")
def reactivate_entity(
    catalog_id: str,
    entidad_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS).organization_id

    names = field_view(current_user, organization_id, catalog_id)

    try:
        with names.errors():
            result = temporal_service.reactivate(
                catalog_id, entidad_id, data.get("fecha_inicio"), data.get("expected_version"), current_user["usuario_id"], names.values_in(data.get("values")),
            )
    except catalog_vigencia.TemporalRejection as error:
        audit_temporal_rejection(current_user, AuditAction.ENTITY_REACTIVATED, error, organization_id, catalog_id, entidad_id)
        raise

    audit_temporal_success(current_user, AuditAction.ENTITY_REACTIVATED, result, organization_id, catalog_id)

    return result


@router.put("/{catalog_id}/vigencia-config")
def set_vigencia_config(
    catalog_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS).organization_id

    try:
        result = catalog_service.set_vigencia_config(catalog_id, data.get("clave_negocio"), data.get("versionado"))
    except catalog_vigencia.TemporalRejection as error:
        audit_temporal_rejection(current_user, AuditAction.SET_VIGENCIA_CONFIG, error, organization_id, catalog_id)
        raise

    audit_service.event(
        current_user, AuditAction.SET_VIGENCIA_CONFIG, organization_id=organization_id, catalog_id=catalog_id,
        metadata={"key_count": len(result["clave_negocio"]), "versioned_count": len(result["versionado"])},
    )

    return result


# --- CAT-LOOKUP, etapa 1: llave de referencia del catalogo origen (ADMIN o SUPER_ADMIN; apagado por defecto) -----------------------------------------------------------


@router.put("/{catalog_id}/reference-key")
def set_reference_key(
    catalog_id: str,
    data: Any = Body(...),
    current_user: dict = Depends(get_current_user),
):
    """Declara (`{"campo_id": "<id>"}`) o retira (`{"campo_id": null}`) la llave de referencia. La autorizacion va primero: VIEWER y EDITOR reciben 403 aunque la funcion este apagada."""

    authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS)

    return catalog_service.set_reference_key(catalog_id, data, current_user)


@router.post("/{catalog_id}/reference-key/control/repair")
def repair_reference_controls(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Reparacion auditada de las tablas de control (§27): vuelve a ejecutar la creacion idempotente. Solo ADMIN o SUPER_ADMIN."""

    authorize_catalog(current_user, catalog_id, Permission.MANAGE_FIELDS)

    return catalog_service.repair_reference_controls(catalog_id, current_user)


@router.post("/{catalog_id}/retention")
def enable_catalog_retention(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Activa «conservar registros dados de baja» en un catalogo ya creado (irreversible). Mismo permiso que crearlo."""

    authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG)

    return catalog_service.enable_retention(catalog_id, current_user)


@router.delete("/{catalog_id}/reference-protection", dependencies=[Depends(require_super_admin)])
def disable_reference_protection(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Desactiva el modo protegido de un catalogo sin llaves declaradas, referencias ni bajas. Solo SUPER_ADMIN; auditado. Conserva reservas y controles."""

    return catalog_service.disable_reference_protection(catalog_id, current_user)


# --- CAT-LOOKUP, etapa 3: lectura de referencias (solo GET) ---------------------------------------------------------------------------------------------------------------


@router.get("/{catalog_id}/fields/{campo_id}/reference-options")
def get_reference_options(
    catalog_id: str,
    campo_id: str,
    q: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    """Opciones paginadas del selector de un campo REFERENCIA. Exige poder capturar en el catalogo DESTINO (no acceso al origen) y devuelve solo llave y presentacion."""

    context = authorize_catalog(current_user, catalog_id, Permission.WRITE_RECORDS, load_catalog=True)

    try:
        return catalog_service.reference_options(context.catalog, campo_id, q=q, limit=limit, cursor=cursor)
    except QueryBudgetExceeded:
        audit_query_rejection(current_user, context.organization_id, catalog_id, "reference-options")
        raise


@router.get("/{catalog_id}/references")
def get_incoming_references(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Catalogos de la misma organizacion cuyos campos apuntan a este. Solo ADMIN o SUPER_ADMIN."""

    catalog = authorize_catalog(current_user, catalog_id, Permission.MANAGE_CATALOG, load_catalog=True).catalog

    return catalog_service.incoming_references(catalog)
