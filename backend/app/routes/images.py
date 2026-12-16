import asyncio
import logging
import os

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)
from starlette.concurrency import run_in_threadpool

from app.services import reference_guard
from app.services.field_names import names_for
from app.services.audit_service import AuditAction, audit_service
from app.services.catalog_folders import images_folder
from app.services.catalog_service import catalog_service
from app.services.ftp_service import (
    ALLOWED_IMAGE_EXTENSIONS,
    UnsafeFtpFilename,
    UnsafeFtpPath,
    UnsafeFtpValue,
    ftp_service,
)
from app.services.image_service import (
    MAX_CONCURRENT_PROCESSING,
    process_uploaded_image,
    read_upload_limited,
)
from app.utils.auth import get_current_user
from app.utils.ops_events import emit_error
from app.utils.authorization import Permission, authorize_catalog

logger = logging.getLogger(__name__)


# Decodificar imagenes es CPU y memoria: se limita cuantas se procesan a la vez.
_processing_slots = asyncio.Semaphore(MAX_CONCURRENT_PROCESSING)


router = APIRouter(
    prefix="/images",
    tags=["Images"],
    dependencies=[Depends(get_current_user)],
)


@router.post(
    "/catalogs/{catalog_id}/records/{registro_id}"
)
async def upload_record_image(
    catalog_id: str,
    registro_id: str,
    field_name: str = Form(...),
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    catalog = authorize_catalog(current_user, catalog_id, Permission.UPLOAD_IMAGE, load_catalog=True).catalog

    organization = catalog_service.get_organization(
        catalog["organizacion_id"]
    )

    fields = catalog_service.get_catalog_fields(
        catalog_id
    )

    field_name = names_for(current_user, catalog["organizacion_id"], catalog_id, lambda _: fields).inn(field_name)

    image_fields = {
        field["nombre_campo"]
        for field in fields
        if field["tipo"].upper() == "IMAGEN"
    }

    if field_name not in image_fields:
        raise HTTPException(
            status_code=400,
            detail="Campo de imagen no valido",
        )

    extension = os.path.splitext(
        file.filename or ""
    )[1].lower()

    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Formato de imagen no permitido",
        )

    # Campo configurado para definir el nombre de la imagen
    name_field = catalog.get("campo_nombre_imagen")

    if not name_field:
        raise HTTPException(
            status_code=400,
            detail="El catalogo no tiene configurado campo_nombre_imagen",
        )

    # Obtener el registro actual
    record = catalog_service.get_record(
        catalog_id=catalog_id,
        registro_id=registro_id,
    )

    # Obtener el valor del campo que define el nombre
    image_name = record.get(name_field)

    if not image_name:
        raise HTTPException(
            status_code=400,
            detail=f"El registro no tiene valor en {name_field}",
        )

    # Mismo criterio de nombre que el renombrado (ftp_service.image_filename).
    try:
        filename = ftp_service.image_filename(image_name, extension)
    except UnsafeFtpFilename:
        raise HTTPException(
            status_code=400,
            detail="El nombre de imagen no es valido",
        )

    # Usar ruta especifica del catalogo si existe.
    # Si no, usar ruta base de la organizacion.
    if not (
        catalog["ruta_imagenes"]
        or organization["ruta_ftp_base"]
    ):
        raise HTTPException(
            status_code=400,
            detail="La organizacion no tiene almacenamiento de imagenes configurado",
        )

    # La carpeta se confina a la de la organizacion del catalogo.
    try:
        folder = images_folder(organization, catalog)
    except UnsafeFtpPath:
        raise HTTPException(
            status_code=400,
            detail="Ruta de imagen no permitida",
        )

    # A-07: la imagen se lee con limite, se valida (firma real, Pillow, dimensiones) y se
    # RECODIFICA. Todo esto ocurre antes de abrir cualquier conexion FTP: un archivo
    # demasiado grande, falso, corrupto o con dimensiones absurdas nunca llega al FTPS.
    content = await read_upload_limited(file)

    async with _processing_slots:
        processed = await run_in_threadpool(
            process_uploaded_image,
            content,
            extension,
            getattr(file, "content_type", None),
        )

    content = processed.data

    # CAT-LOOKUP: un registro dado de baja no se modifica; se comprueba ANTES de tocar el archivo (la escritura en la base lo vuelve a comprobar).
    reference_guard.assert_record_active(catalog, registro_id)

    try:
        # Politica de sobrescritura: solo se reemplaza la imagen ACTUAL de este mismo
        # registro. Si el archivo ya existe y no es la imagen guardada en este registro
        # (otro registro con el mismo nombre, otro catalogo de la organizacion...), no
        # se sobrescribe en silencio.
        if str(record.get(field_name) or "") != filename and ftp_service.file_exists(
            folder, filename
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Ya existe una imagen con ese nombre que no pertenece a este registro"
                ),
            )

        ftp_service.upload_image(
            folder,
            filename,
            content,
        )

        catalog_service.update_image_field(
            catalog_id=catalog_id,
            registro_id=registro_id,
            field_name=field_name,
            filename=filename,
            user=current_user["usuario_id"],
        )

        # A-16: sin el nombre del archivo (sale del valor de negocio, p. ej. un nombre de persona) ni la ruta
        # del FTP; solo extension, tamano y si reemplazo una imagen previa.
        audit_service.event(
            current_user,
            AuditAction.UPLOAD_IMAGE,
            organization_id=catalog["organizacion_id"],
            catalog_id=catalog_id,
            record_id=registro_id,
            field=field_name,
            metadata={
                "extension": extension,
                "size_bytes": len(content),
                "replaced": bool(record.get(field_name)),
            },
        )

        return {
            "status": "ok",
            "message": "Imagen subida correctamente",
            "filename": filename,
        }

    except HTTPException:
        raise

    except UnsafeFtpValue:
        raise HTTPException(
            status_code=400,
            detail="Nombre de archivo no permitido",
        )

    except Exception:
        # Detalle solo en el log del servidor: al cliente no se le devuelven mensajes
        # internos (rutas o respuestas del FTP).
        logger.exception("Error al guardar la imagen del registro %s", registro_id)
        emit_error(route="/images/catalogs/{catalog_id}/records/{registro_id}", method="POST")

        raise HTTPException(
            status_code=500,
            detail="No se pudo guardar la imagen",
        )


@router.get(
    "/catalogs/{catalog_id}/records/{registro_id}/exists"
)
def check_record_image_exists(
    catalog_id: str,
    registro_id: str,
    field_name: str,
    current_user: dict = Depends(get_current_user),
):
    # Obtener configuración del catálogo
    catalog = authorize_catalog(current_user, catalog_id, Permission.READ, load_catalog=True).catalog

    # Obtener organización
    organization = catalog_service.get_organization(
        catalog["organizacion_id"]
    )

    # Validar que field_name realmente sea un campo IMAGEN
    fields = catalog_service.get_catalog_fields(
        catalog_id
    )
    field_name = names_for(current_user, catalog["organizacion_id"], catalog_id, lambda _: fields).inn(field_name)

    image_fields = {
        field["nombre_campo"]
        for field in fields
        if field["tipo"].upper() == "IMAGEN"
    }

    if field_name not in image_fields:
        raise HTTPException(
            status_code=400,
            detail="Campo de imagen no valido",
        )

    # Obtener registro
    record = catalog_service.get_record(
        catalog_id=catalog_id,
        registro_id=registro_id,
    )

    # Obtener nombre del archivo guardado en BigQuery
    filename = record.get(field_name)

    # Si BigQuery no tiene archivo registrado
    if not filename:
        return {
            "exists": False,
            "status": "not_registered",
            "filename": None,
        }

    # Obtener ruta FTP (confinada a la carpeta de la organizacion del catalogo)
    if not (
        catalog["ruta_imagenes"]
        or organization["ruta_ftp_base"]
    ):
        raise HTTPException(
            status_code=400,
            detail="La organizacion no tiene almacenamiento de imagenes configurado",
        )

    try:
        folder = images_folder(organization, catalog)
    except UnsafeFtpPath:
        raise HTTPException(
            status_code=400,
            detail="Ruta de imagen no permitida",
        )

    try:
        # Validar existencia física en FTP
        exists = ftp_service.file_exists(
            folder,
            str(filename),
        )

        return {
            "exists": exists,
            "status": (
                "available"
                if exists
                else "missing"
            ),
            "filename": filename,
        }

    except UnsafeFtpValue:
        # El valor guardado en el registro no es un nombre de archivo valido:
        # no se envia nada al FTP.
        raise HTTPException(
            status_code=400,
            detail="Nombre de archivo no permitido",
        )