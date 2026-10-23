import copy

from fastapi import APIRouter, Body, Depends

from app.config import settings
from app.services.audit_service import AuditAction, audit_service
from app.services.bigquery_service import bigquery_service
from app.services.organization_service import organization_service
from app.services.email_domains import email_domain_service
from app.services.visibility import serialize_organizations
from app.utils.auth import get_current_user, require_super_admin
from app.utils.authorization import Permission, authorize_organization, visible_organization_ids
from app.utils.cache import metadata_cache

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
        url_publica_base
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


@router.post(
    "",
    dependencies=[Depends(require_super_admin)],
)
def create_organization(
    data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    result = organization_service.create_organization(
        nombre=data["nombre"],
        codigo=data["codigo"],
        proyecto_bigquery=data["proyecto_bigquery"],
        dataset_catalogos=data["dataset_catalogos"],
        ruta_ftp_base=data.get("ruta_ftp_base") or None,
        url_publica_base=data.get("url_publica_base") or None,
    )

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
    result = organization_service.update_organization(
        organizacion_id=organization_id,
        nombre=data["nombre"],
        codigo=data["codigo"],
        proyecto_bigquery=data["proyecto_bigquery"],
        dataset_catalogos=data["dataset_catalogos"],
        ruta_ftp_base=data.get("ruta_ftp_base") or None,
        url_publica_base=data.get("url_publica_base") or None,
    )

    audit_service.event(
        current_user,
        AuditAction.UPDATE_ORGANIZATION,
        organization_id=organization_id,
        after=data["nombre"],
    )

    return result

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