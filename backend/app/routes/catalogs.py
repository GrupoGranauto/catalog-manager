import asyncio
import datetime
import json
import logging
import os

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Response, UploadFile
from starlette.concurrency import run_in_threadpool

from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.catalog_export_service import catalog_export_service
from app.services.catalog_import_service import catalog_import_service
from app.services.bq_policy import MAX_FILTERS_PARAM_LENGTH, QueryBudgetExceeded
from app.services.catalog_service import ExportTooLarge, UnmanagedTableError, catalog_service
from app.services.ftp_service import (
    UnsafeFtpFilename,
    UnsafeFtpPath,
    UnsafeFtpValue,
    ftp_service,
)
from app.services.tabular_file_service import read_import_upload
from app.utils.auth import check_org_permission, get_current_user, require_super_admin

logger = logging.getLogger(__name__)

ADMIN_ROLES = {"ADMIN"}
EDITOR_ROLES = {"ADMIN", "EDITOR"}
ANY_ROLES = {"ADMIN", "EDITOR", "VIEWER"}

# Leer/procesar archivos tabulares cuesta CPU y memoria: se limita cuantos a la vez.
MAX_CONCURRENT_IMPORTS = 3
_import_slots = asyncio.Semaphore(MAX_CONCURRENT_IMPORTS)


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


@router.get("")
def get_catalogs(
    organization_id: str,
    activo: bool = True,
    current_user: dict = Depends(get_current_user),
):
    check_org_permission(current_user, organization_id, ANY_ROLES)

    catalogs = catalog_service.get_catalogs(
        organization_id,
        activo=activo,
    )

    return {
        "total": len(catalogs),
        "data": catalogs,
    }


@router.get("/{catalog_id}")
def get_catalog(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    catalog = catalog_service.get_catalog(
        catalog_id
    )

    check_org_permission(
        current_user, catalog["organizacion_id"], ANY_ROLES
    )

    return catalog


@router.get("/{catalog_id}/schema")
def get_catalog_schema(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    catalog = catalog_service.get_catalog(
        catalog_id
    )

    check_org_permission(
        current_user, catalog["organizacion_id"], ANY_ROLES
    )

    fields = catalog_service.get_catalog_fields(
        catalog_id
    )

    return {
        "catalog": catalog,
        "fields": fields,
    }


@router.post("/{catalog_id}/create-table")
def create_catalog_table(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ADMIN_ROLES)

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

    audit_service.event(
        current_user,
        AuditAction.CREATE_OR_UPDATE_TABLE,
        organization_id=organization_id,
        catalog_id=catalog_id,
        metadata={"added_columns": result.get("added_columns")},
    )

    return result


@router.get("/{catalog_id}/table-status")
def get_catalog_table_status(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ANY_ROLES)

    return {
        "exists": catalog_service.table_exists(catalog_id)
    }


@router.put("/{catalog_id}/fields/{campo_id}")
def update_catalog_field(
    catalog_id: str,
    campo_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ADMIN_ROLES)

    result = catalog_service.update_catalog_field(
        catalog_id=catalog_id,
        campo_id=campo_id,
        etiqueta=data["etiqueta"],
        tipo=data["tipo"],
        obligatorio=data.get("obligatorio", False),
        orden=data["orden"],
    )

    audit_service.event(
        current_user,
        AuditAction.UPDATE_FIELD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=campo_id,
    )

    return result


@router.delete("/{catalog_id}/fields/{campo_id}")
def delete_catalog_field(
    catalog_id: str,
    campo_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ADMIN_ROLES)

    result = catalog_service.deactivate_catalog_field(
        catalog_id=catalog_id,
        campo_id=campo_id,
    )

    audit_service.event(
        current_user,
        AuditAction.DELETE_FIELD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=campo_id,
    )

    return result


@router.delete("/{catalog_id}")
def delete_catalog(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ADMIN_ROLES)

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
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ADMIN_ROLES)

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
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ADMIN_ROLES)

    result = catalog_service.request_permanent_deletion(
        catalog_id, current_user["email"]
    )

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
    delete_physical_table = data.get("delete_physical_table", False)

    try:
        result = catalog_service.approve_permanent_deletion(
            catalog_id,
            delete_physical_table=delete_physical_table,
        )
    except UnmanagedTableError:
        # El DROP se rechazo: la tabla fisica no es de este catalogo. Queda
        # constancia del intento y no se borro ni la tabla ni el catalogo.
        audit_service.event(
            current_user,
            AuditAction.DROP_TABLE_REJECTED_UNMANAGED,
            outcome=Outcome.REJECTED,
            status_code=409,
            catalog_id=catalog_id,
            metadata={"delete_physical_table": bool(delete_physical_table)},
        )
        raise

    audit_service.event(
        current_user,
        AuditAction.APPROVE_DELETE_CATALOG,
        catalog_id=catalog_id,
        metadata={"delete_physical_table": bool(delete_physical_table)},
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
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ANY_ROLES)

    parsed_filters = parse_filters_param(filters)

    try:
        return catalog_service.list_records_page(
            catalog_id,
            limit=limit,
            offset=offset,
            search=search,
            filters=parsed_filters,
        )
    except QueryBudgetExceeded:
        audit_query_rejection(current_user, organization_id, catalog_id, "list-records")
        raise


@router.get("/{catalog_id}/records/distinct")
def get_catalog_distinct_values(
    catalog_id: str,
    field: str,
    current_user: dict = Depends(get_current_user),
):
    """Valores distintos (con conteo) de una columna, para el filtro de cabecera. Debe ir
    ANTES de /records/{registro_id}."""

    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ANY_ROLES)

    try:
        return catalog_service.get_distinct_values(catalog_id, field)
    except QueryBudgetExceeded:
        audit_query_rejection(current_user, organization_id, catalog_id, "distinct-values")
        raise


@router.get("/{catalog_id}/export")
def export_catalog_records(
    catalog_id: str,
    format: str = "xlsx",
    columns: str | None = None,
    filters: str | None = None,
    search: str | None = None,
    current_user: dict = Depends(get_current_user),
):
    if format not in ("xlsx", "csv"):
        raise HTTPException(
            status_code=400,
            detail="El formato debe ser 'xlsx' o 'csv'",
        )

    catalog = catalog_service.get_catalog(catalog_id)

    check_org_permission(
        current_user, catalog["organizacion_id"], ANY_ROLES
    )

    fields = catalog_service.get_catalog_fields(catalog_id)

    parsed_filters = parse_filters_param(filters)

    if columns:
        requested = {c.strip().upper() for c in columns.split(",") if c.strip()}
        known = {f["nombre_campo"].upper() for f in fields}
        unknown = requested - known

        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Columnas no validas: {', '.join(sorted(unknown))}",
            )

        # Se respeta el orden del catalogo, no el orden en que se eligieron.
        fields = [f for f in fields if f["nombre_campo"].upper() in requested]

        if not fields:
            raise HTTPException(
                status_code=400,
                detail="Elige al menos una columna para exportar",
            )

    search_term = (search or "").strip()

    # A-09: busqueda y filtros se aplican en BigQuery (los mismos que ve el usuario en
    # pantalla) y la consulta pide como maximo MAX_EXPORT_ROWS + 1 filas: si no caben, se
    # rechaza (400) sin haber descargado la tabla. El archivo va en orden de creacion.
    try:
        records = catalog_service.export_records(
            catalog_id,
            search=search_term,
            filters=parsed_filters,
            column_count=len(fields),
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

    if format == "csv":
        content = catalog_export_service.build_csv(fields, records)
        media_type = "text/csv; charset=utf-8"
    else:
        content = catalog_export_service.build_xlsx(fields, records)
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
            "column_count": len(fields),
            "format": format,
            "filters_applied": bool(parsed_filters),
            "search_applied": bool(search_term),
        },
    )

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="export_{datetime.date.today().isoformat()}.{format}"'
            )
        },
    )


@router.get("/{catalog_id}/records/{registro_id}")
def get_catalog_record(
    catalog_id: str,
    registro_id: str,
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ANY_ROLES)

    return catalog_service.get_record(
        catalog_id=catalog_id,
        registro_id=registro_id,
    )


@router.post("/{catalog_id}/records")
def create_catalog_record(
    catalog_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, EDITOR_ROLES)

    # El valor que nombra la imagen alimenta nombres de archivo en el FTP.
    validate_image_name_value(
        catalog_service.get_catalog(catalog_id), data
    )

    result = catalog_service.create_record(
        catalog_id=catalog_id,
        data=data,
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
    catalog = catalog_service.get_catalog(
        catalog_id
    )

    check_org_permission(
        current_user, catalog["organizacion_id"], EDITOR_ROLES
    )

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
    validate_image_name_value(catalog, data)

    # Plan de renombrado de fotos. TODO se valida ANTES de tocar BigQuery o el
    # FTP: un valor malicioso termina en 400 sin ninguna llamada al FTP.
    rename_plan = []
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
            folder = ftp_service.resolve_folder(
                organization["ruta_ftp_base"],
                catalog["ruta_imagenes"],
            )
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

    result = catalog_service.update_record(
        catalog_id=catalog_id,
        registro_id=registro_id,
        data=data,
    )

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
    check_org_permission(
        current_user, data["organizacion_id"], ADMIN_ROLES
    )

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
    )

    audit_service.event(
        current_user,
        AuditAction.CREATE_CATALOG,
        organization_id=data["organizacion_id"],
        catalog_id=result.get("catalogo_id"),
        after=data["nombre"],
    )

    return result


@router.get("/{catalog_id}/import-template")
def download_import_template(
    catalog_id: str,
    current_user: dict = Depends(get_current_user),
):
    catalog = catalog_service.get_catalog(catalog_id)

    check_org_permission(
        current_user, catalog["organizacion_id"], EDITOR_ROLES
    )

    fields = catalog_service.get_catalog_fields(catalog_id)

    return Response(
        content=catalog_import_service.build_template(catalog, fields),
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="plantilla.xlsx"'
        },
    )


@router.post("/{catalog_id}/import-records")
async def import_records_into_catalog(
    catalog_id: str,
    file: UploadFile = File(...),
    key_fields: str | None = Form(None),
    on_duplicate: str = Form("skip"),
    current_user: dict = Depends(get_current_user),
):
    organization_id = None
    parsed_key_fields: list = []

    try:
        organization_id = catalog_service.get_catalog_organization_id(
            catalog_id
        )
        check_org_permission(current_user, organization_id, EDITOR_ROLES)

        parsed_key_fields = parse_json_form("key_fields", key_fields, list)

        if not all(isinstance(key, str) for key in parsed_key_fields):
            raise HTTPException(status_code=400, detail="Parámetro key_fields no válido")

        # A-08: lectura por bloques con limite (413); no se vuelve a confiar en un preview previo:
        # el archivo recibido aqui se valida de nuevo (parse_file) con los mismos controles.
        content = await read_import_upload(file)

        async with _import_slots:
            result = await run_in_threadpool(
                catalog_import_service.import_records_into_catalog,
                catalog_id=catalog_id,
                filename=file.filename or "",
                content=content,
                user=current_user["email"],
                key_fields=parsed_key_fields,
                on_duplicate=on_duplicate,
            )
    except Exception as error:
        # A-16: constancia del rechazo/fallo de la importacion (un solo evento; sin contenido del archivo).
        audit_operation_error(
            current_user, AuditAction.IMPORT_RECORDS, error,
            organization_id=organization_id, catalog_id=catalog_id,
            metadata={"on_duplicate": on_duplicate},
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
        },
    )

    return result


@router.post("/preview-file")
async def preview_catalog_file(
    organization_id: str = Form(...),
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    # A-08: parsear un archivo es costoso; no basta con estar autenticado. La organizacion
    # viene en el request pero el permiso se comprueba aqui, en el backend (VIEWER, otra
    # organizacion o sin rol -> 403; SUPER_ADMIN pasa).
    check_org_permission(current_user, organization_id, EDITOR_ROLES)

    content = await read_import_upload(file)

    async with _import_slots:
        return await run_in_threadpool(
            catalog_import_service.preview_file,
            filename=file.filename or "",
            content=content,
        )


@router.post("/import-file")
async def import_catalog_from_file(
    organization_id: str = Form(...),
    nombre: str = Form(...),
    descripcion: str = Form(""),
    tabla_bigquery: str = Form(...),
    permite_imagenes: bool = Form(False),
    campo_nombre_imagen: str | None = Form(None),
    field_types: str | None = Form(None),
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    try:
        check_org_permission(current_user, organization_id, ADMIN_ROLES)

        parsed_field_types = parse_json_form("field_types", field_types, dict)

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
                user=current_user["email"],
                field_types=parsed_field_types,
            )
    except Exception as error:
        audit_operation_error(
            current_user, AuditAction.IMPORT_CATALOG_FROM_FILE, error, organization_id=organization_id,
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
    organization_id = catalog_service.get_catalog_organization_id(
        catalog_id
    )
    check_org_permission(current_user, organization_id, ADMIN_ROLES)

    result = catalog_service.create_catalog_field(
        catalog_id=catalog_id,
        nombre_campo=data["nombre_campo"],
        etiqueta=data["etiqueta"],
        tipo=data["tipo"],
        obligatorio=data.get(
            "obligatorio",
            False,
        ),
        orden=data["orden"],
    )

    audit_service.event(
        current_user,
        AuditAction.CREATE_FIELD,
        organization_id=organization_id,
        catalog_id=catalog_id,
        field=data["nombre_campo"],
    )

    return result

@router.delete("/{catalog_id}/records/{registro_id}")
def delete_catalog_record(
    catalog_id: str,
    registro_id: str,
    current_user: dict = Depends(get_current_user),
):
    catalog = catalog_service.get_catalog(
        catalog_id
    )

    check_org_permission(
        current_user, catalog["organizacion_id"], EDITOR_ROLES
    )

    organization = catalog_service.get_organization(
        catalog["organizacion_id"]
    )

    image_files = catalog_service.get_record_image_files(
        catalog_id=catalog_id,
        registro_id=registro_id,
    )

    deleted_images = []
    missing_images = []
    rejected_images = []

    if catalog["ruta_imagenes"] or organization["ruta_ftp_base"]:
        try:
            folder = ftp_service.resolve_folder(
                organization["ruta_ftp_base"],
                catalog["ruta_imagenes"],
            )
        except UnsafeFtpPath:
            folder = None

        for image in image_files:
            filename = image["filename"]

            # Lo guardado en el registro nunca se envia al FTP si no es un
            # nombre valido, ni si la carpeta configurada no es segura.
            if folder is None:
                rejected_images.append(image["field_name"])
                continue

            try:
                ftp_service.safe_filename(filename)
            except UnsafeFtpFilename:
                rejected_images.append(image["field_name"])
                continue

            try:
                deleted = ftp_service.delete_image(
                    folder,
                    filename,
                )

                if deleted:
                    deleted_images.append(filename)
                else:
                    missing_images.append(filename)

            except Exception:
                # El registro se borra igual; el fallo de FTP queda solo en el log.
                logger.exception("No se pudo borrar una imagen del registro %s", registro_id)
                missing_images.append(filename)

    result = catalog_service.delete_record(
        catalog_id=catalog_id,
        registro_id=registro_id,
    )

    audit_service.event(
        current_user,
        AuditAction.DELETE_RECORD,
        organization_id=catalog["organizacion_id"],
        catalog_id=catalog_id,
        record_id=registro_id,
        metadata={
            "deleted_images": len(deleted_images),
            "missing_images": len(missing_images),
            "rejected_images": len(rejected_images),
        },
    )

    return {
        **result,
        "deleted_images": deleted_images,
        "missing_images": missing_images,
        "rejected_images": rejected_images,
    }