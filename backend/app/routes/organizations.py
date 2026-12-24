import copy
import os

from fastapi import APIRouter, Body, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.bigquery_service import bigquery_service
from app.services.catalog_dataset_service import CatalogDatasetRejection, catalog_dataset_service
from app.services.catalog_service import catalog_service
from app.services.branding_service import FORMAT_EXTENSION, HAS_LOGO_COLUMN, LOGO_MAX_BYTES, branding_service
from app.services.image_service import process_uploaded_image, read_upload_limited
from app.routes.images import _processing_slots              # mismo tope global de imagenes decodificandose a la vez
from app.services.organization_service import organization_service
from app.services.email_domains import email_domain_service
from app.services.visibility import serialize_organizations
from app.utils.auth import get_current_user, require_super_admin
from app.utils.authorization import Permission, authorize_organization, visible_organization_ids
from app.utils.cache import metadata_cache
from app.utils.org_colors import parse_color_payload, with_resolved_colors

ORGANIZATIONS_CACHE_KEY = ("organizations", "active")


router = APIRouter(
    prefix="/organizations",
    tags=["Organizations"],
    dependencies=[Depends(get_current_user)],
)


@router.get("")
def get_organizations(
    current_user: dict = Depends(get_current_user),
):
    # Un fallo de BigQuery llega al manejador global (500 generico + traceback en el log).
    query = f"""
    SELECT
        organizacion_id,
        nombre,
        codigo,
        proyecto_bigquery,
        dataset_catalogos,
        activo,
        ruta_ftp_base,
        url_publica_base,
        color_icono_fondo,
        color_icono_texto,
        {HAS_LOGO_COLUMN}
    FROM `{settings.google_cloud_project}.{settings.catalog_manager_dataset}.organizaciones`
    WHERE activo = TRUE
    ORDER BY nombre
    """

    # La lista completa se cachea unos segundos (se vacia al escribir);
    # el filtrado por usuario se hace siempre sobre una copia.
    hit, cached = metadata_cache.get(ORGANIZATIONS_CACHE_KEY)

    if hit:
        organizations = copy.deepcopy(cached)
    else:
        organizations = bigquery_service.query_to_list(query)
        metadata_cache.set(
            ORGANIZATIONS_CACHE_KEY, copy.deepcopy(organizations)
        )

    # Colores del icono: siempre presentes y validos (NULL, vacio o invalido -> predeterminados; las organizaciones antiguas no se rompen).
    organizations = [with_resolved_colors(org) for org in organizations]

    # ADMIN: sus organizaciones; VIEWER/EDITOR: solo las que tienen al menos un catalogo asignado (nunca una organizacion vacia).
    visible = visible_organization_ids(current_user)

    if visible is not None:
        organizations = [
            org for org in organizations
            if org["organizacion_id"] in visible
        ]

    # Metadata de infraestructura solo para SUPER_ADMIN y el ADMIN de cada organizacion; VIEWER/EDITOR reciben unicamente los campos funcionales.
    organizations = serialize_organizations(current_user, organizations)

    return {
        "total": len(organizations),
        "data": organizations
    }


def _audit_config_rejection(current_user, action, error, organization_id):
    """Rechazo de la configuracion BigQuery de una organizacion: actor, operacion, codigo estable y organizacion si ya existe (sin listas ni mensajes de BigQuery)."""

    audit_service.event(
        current_user, action, outcome=Outcome.REJECTED, status_code=error.status_code, organization_id=organization_id, metadata={"code": error.code},
    )


@router.post(
    "",
    dependencies=[Depends(require_super_admin)],
)
def create_organization(
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    try:
        result = organization_service.create_organization(
            nombre=data["nombre"],
            codigo=data["codigo"],
            # D13: ausentes = rechazo CATALOG_DATASET_INVALID (400), no un error 500.
            proyecto_bigquery=data.get("proyecto_bigquery"),
            dataset_catalogos=data.get("dataset_catalogos"),
            ruta_ftp_base=data.get("ruta_ftp_base") or None,
            url_publica_base=data.get("url_publica_base") or None,
            colors=parse_color_payload(data),
        )
    except CatalogDatasetRejection as error:
        _audit_config_rejection(current_user, AuditAction.CREATE_ORGANIZATION, error, None)
        raise

    audit_service.event(
        current_user,
        AuditAction.CREATE_ORGANIZATION,
        organization_id=result.get("organizacion_id"),
        after=data["nombre"],
    )

    return result


@router.put(
    "/{organization_id}",
    dependencies=[Depends(require_super_admin)],
)
def update_organization(
    organization_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    try:
        result = organization_service.update_organization(
            organizacion_id=organization_id,
            nombre=data["nombre"],
            codigo=data["codigo"],
            # D13: un valor ausente conserva el actual y se valida la pareja final.
            proyecto_bigquery=data.get("proyecto_bigquery"),
            dataset_catalogos=data.get("dataset_catalogos"),
            ruta_ftp_base=data.get("ruta_ftp_base") or None,
            url_publica_base=data.get("url_publica_base") or None,
            colors=parse_color_payload(data),
        )
    except CatalogDatasetRejection as error:
        _audit_config_rejection(current_user, AuditAction.UPDATE_ORGANIZATION, error, organization_id)
        raise

    audit_service.event(
        current_user,
        AuditAction.UPDATE_ORGANIZATION,
        organization_id=organization_id,
        after=data["nombre"],
    )

    return result

# --- Datasets destino disponibles para crear/importar catalogos (F-B; ver docs/catalog-datasets.md) --------------------------------------------------------------
@router.get("/{organization_id}/catalog-datasets")
def list_catalog_datasets(
    organization_id: str,
    current_user: dict = Depends(get_current_user),
):
    # Misma autorizacion que crear un catalogo (ADMIN de ESTA organizacion o SUPER_ADMIN): VIEWER, EDITOR y el ADMIN de otra organizacion reciben 403, asi que no se pueden enumerar
    # datasets ajenos. La lista sale de la allowlist de la organizacion (no de BigQuery) y BigQuery solo confirma que existan. Sin cache en v1.
    authorize_organization(current_user, organization_id, Permission.MANAGE_CATALOG)

    organization = catalog_service.get_organization(organization_id)

    return catalog_dataset_service.options(organization, organization_id)


# --- Dominios de correo de la organizacion (elegibilidad de login; un dominio NUNCA concede acceso: docs/dominios-organizacion.md) -----------------------------
@router.get("/{organization_id}/domains")
def list_organization_domains(
    organization_id: str,
    current_user: dict = Depends(get_current_user),
):
    # SUPER_ADMIN y el ADMIN de ESTA organizacion (solo lectura); VIEWER, EDITOR y el ADMIN de otra organizacion reciben 403.
    authorize_organization(current_user, organization_id, Permission.MANAGE_CATALOG)

    return email_domain_service.list_domains(current_user, organization_id)


@router.post(
    "/{organization_id}/domains",
    dependencies=[Depends(require_super_admin)],
)
def create_organization_domain(
    organization_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    return email_domain_service.create_domain(
        current_user, organization_id, data.get("dominio"), principal=data.get("principal") is True
    )


@router.put(
    "/{organization_id}/domains/{domain_id}",
    dependencies=[Depends(require_super_admin)],
)
def update_organization_domain(
    organization_id: str,
    domain_id: str,
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    return email_domain_service.update_domain(current_user, organization_id, domain_id, data)


@router.delete(
    "/{organization_id}/domains/{domain_id}",
    dependencies=[Depends(require_super_admin)],
)
def disable_organization_domain(
    organization_id: str,
    domain_id: str,
    current_user: dict = Depends(get_current_user),
):
    # Baja logica (activo = FALSE): no borra usuarios, roles ni catalogos.
    return email_domain_service.disable_domain(current_user, organization_id, domain_id)


# --- Logo de la organizacion (docs/logos-organizacion.md). El navegador recibe SOLO los bytes de la imagen; la referencia interna y la ruta FTP nunca salen. -----------------
LOGO_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")


@router.get("/{organization_id}/logo")
def get_organization_logo(
    organization_id: str,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    # Acceso EFECTIVO a la organizacion (la regla de siempre): VIEWER/EDITOR con al menos un catalogo asignado, ADMIN de esa organizacion y SUPER_ADMIN.
    # Que la URL del navegador diga /organizations/X no autoriza nada: se vuelve a comprobar aqui.
    authorize_organization(current_user, organization_id, Permission.READ)

    logo = branding_service.read(organization_id)
    headers = {"ETag": logo.etag, "Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"}

    if request.headers.get("if-none-match") == logo.etag:
        return Response(status_code=304, headers=headers)

    return Response(content=logo.data, media_type=logo.content_type, headers=headers)


@router.put("/{organization_id}/logo")
async def upload_organization_logo(
    organization_id: str,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
):
    # Solo SUPER_ADMIN y el ADMIN de ESTA organizacion (MANAGE_CATALOG); VIEWER, EDITOR y el ADMIN de otra organizacion reciben 403 antes de leer el archivo.
    authorize_organization(current_user, organization_id, Permission.MANAGE_CATALOG)

    extension = os.path.splitext(file.filename or "")[1].lower()

    if extension not in LOGO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Formato de imagen no permitido")

    # Misma validacion que las fotos de registros (limite por bloques, firma real, Pillow, dimensiones, recodificacion sin metadatos), con el limite del logo (2 MB).
    # Todo ocurre antes de abrir cualquier conexion FTP. SVG no se admite.
    content = await read_upload_limited(file, LOGO_MAX_BYTES)

    async with _processing_slots:
        processed = await run_in_threadpool(
            process_uploaded_image, content, extension, getattr(file, "content_type", None), LOGO_MAX_BYTES
        )

    # El nombre fisico lo decide el servidor a partir del formato REAL; el nombre del archivo subido se descarta.
    return await run_in_threadpool(
        branding_service.save, current_user, organization_id, processed.data, FORMAT_EXTENSION[processed.format]
    )


@router.delete("/{organization_id}/logo")
def remove_organization_logo(
    organization_id: str,
    current_user: dict = Depends(get_current_user),
):
    authorize_organization(current_user, organization_id, Permission.MANAGE_CATALOG)

    return branding_service.remove(current_user, organization_id)