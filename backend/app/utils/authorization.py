"""A-17: autorizacion central de organizaciones y catalogos.

Una sola fuente de verdad para "que puede hacer cada rol" (`ROLE_PERMISSIONS`) y dos funciones que toda ruta
con recursos organizacionales usa:

* `authorize_organization(user, organization_id, permission)`: permiso sobre una organizacion que la propia
  ruta ya determino (alta de catalogo, preview de archivo, listado de catalogos).
* `authorize_catalog(user, catalog_id, permission)`: resuelve la organizacion REAL del catalogo en el servidor
  (nunca la que mande el cliente) y decide con el rol del usuario EN ESA organizacion. Devuelve un
  `AuthorizedContext` con lo ya validado (organizacion, rol, y el catalogo si se pidio) para que la ruta lo use
  y no vuelva a confiar en cuerpo, query ni cabeceras.

Orden: identidad (`get_current_user`, A-02: token, proveedor, dominio, usuario activo) -> limite de frecuencia
(A-15) -> AUTORIZACION (aqui) -> lectura de archivos / BigQuery / FTP. SUPER_ADMIN tiene alcance global, pero solo
llega aqui con la identidad ya validada.

Politica de errores: catalogo inexistente = 404 ("Catalogo no encontrado"); catalogo existente sin permiso del
usuario (otra organizacion o rol insuficiente) = 403 con un mensaje unico y generico. Las rutas que solo puede
usar SUPER_ADMIN (roles, auditoria, organizaciones, aprobar borrado) siguen usando `require_super_admin`.

Los rechazos de usuarios AUTENTICADOS se auditan (A-16) con un evento normalizado, limitado a uno cada 5 minutos
por usuario/recurso/permiso para que un cliente insistente no genere escrituras ilimitadas en BigQuery.
"""

from dataclasses import dataclass
from enum import Enum

from fastapi import HTTPException

from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.catalog_service import catalog_service
from app.utils.ops_events import OpsEvent, Severity, emit
from app.utils.rate_limit import rate_limiter

MSG_DENIED = "No tienes permiso para esta accion en esta organizacion"

# Cada cuanto se audita, como maximo, el mismo rechazo (usuario + recurso + permiso).
REJECTION_AUDIT_WINDOW_SECONDS = 300


class Role(str, Enum):
    VIEWER = "VIEWER"
    EDITOR = "EDITOR"
    ADMIN = "ADMIN"


SUPER_ADMIN = "SUPER_ADMIN"      # no es un rol de organizacion: alcance global (is_super_admin)


class Permission(str, Enum):
    READ = "READ"                        # ver organizacion/catalogo/esquema/registros/imagenes
    EXPORT = "EXPORT"                    # exportar registros
    WRITE_RECORDS = "WRITE_RECORDS"      # crear, editar y borrar registros
    IMPORT_RECORDS = "IMPORT_RECORDS"    # preview de archivo, plantilla e import-records
    UPLOAD_IMAGE = "UPLOAD_IMAGE"        # subir/reemplazar imagenes de un registro
    IMPORT_FILE = "IMPORT_FILE"          # crear un catalogo desde un archivo
    MANAGE_FIELDS = "MANAGE_FIELDS"      # crear, editar y desactivar campos
    MANAGE_CATALOG = "MANAGE_CATALOG"    # crear catalogo/tabla, desactivar, reactivar, solicitar borrado


_VIEWER = frozenset({Permission.READ, Permission.EXPORT})
_EDITOR = _VIEWER | {Permission.WRITE_RECORDS, Permission.IMPORT_RECORDS, Permission.UPLOAD_IMAGE}
_ADMIN = _EDITOR | {Permission.IMPORT_FILE, Permission.MANAGE_FIELDS, Permission.MANAGE_CATALOG}

# La unica matriz de permisos del backend. SUPER_ADMIN: todos, en cualquier organizacion.
ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset(_VIEWER),
    Role.EDITOR: frozenset(_EDITOR),
    Role.ADMIN: frozenset(_ADMIN),
}


@dataclass(frozen=True)
class AuthorizedContext:
    """Resultado de una autorizacion: lo que la ruta debe usar a partir de aqui."""

    organization_id: str
    role: str                      # "VIEWER" | "EDITOR" | "ADMIN" | "SUPER_ADMIN"
    permission: Permission
    catalog_id: str | None = None
    catalog: dict | None = None    # solo si se pidio load_catalog=True


def role_for(user: dict, organization_id: str) -> str | None:
    """Rol efectivo del usuario en esa organizacion segun lo resuelto por el backend (A-02), o None."""

    if user.get("is_super_admin"):
        return SUPER_ADMIN

    best = None

    for assignment in user.get("roles", []):
        if assignment.get("organizacion_id") != organization_id:
            continue

        try:
            role = Role(str(assignment.get("rol")).upper())
        except ValueError:
            continue                      # rol desconocido en la base: no concede nada

        if best is None or len(ROLE_PERMISSIONS[role]) > len(ROLE_PERMISSIONS[best]):
            best = role

    return best.value if best else None


def can(role: str | None, permission: Permission) -> bool:
    if role == SUPER_ADMIN:
        return True

    return role is not None and permission in ROLE_PERMISSIONS.get(Role(role), frozenset())


def _deny(user: dict, organization_id: str, catalog_id: str | None, permission: Permission) -> HTTPException:
    """403 generico + constancia auditada (acotada) del rechazo de un usuario autenticado."""

    key = f"authz:{user.get('usuario_id')}:{organization_id}:{catalog_id or '-'}:{permission.value}"

    if rate_limiter.warn_once(key, REJECTION_AUDIT_WINDOW_SECONDS):
        # A-24: mismo acotamiento que la auditoria; sin usuario, organizacion ni catalogo (solo el permiso).
        emit(OpsEvent.ACCESS_REJECTED, Severity.WARNING, permission=permission.value, status_code=403)

        audit_service.event(
            user,
            AuditAction.ACCESS_REJECTED,
            outcome=Outcome.REJECTED,
            status_code=403,
            organization_id=organization_id,
            catalog_id=catalog_id,
            metadata={"permission": permission.value},
        )

    return HTTPException(status_code=403, detail=MSG_DENIED)


def authorize_organization(
    user: dict,
    organization_id: str,
    permission: Permission,
    *,
    catalog_id: str | None = None,
    catalog: dict | None = None,
) -> AuthorizedContext:
    role = role_for(user, organization_id)

    if not can(role, permission):
        raise _deny(user, organization_id, catalog_id, permission)

    return AuthorizedContext(organization_id, role, permission, catalog_id, catalog)


def authorize_catalog(
    user: dict,
    catalog_id: str,
    permission: Permission,
    *,
    organization_id: str | None = None,
    load_catalog: bool = False,
) -> AuthorizedContext:
    """Autoriza sobre el catalogo usando SU organizacion real. `organization_id` es opcional y solo sirve
    para exigir coherencia cuando una ruta recibe ambos: si no coincide con la real, se deniega."""

    if load_catalog:
        catalog = catalog_service.get_catalog(catalog_id)          # 404 si no existe
        real_organization = catalog["organizacion_id"]
    else:
        catalog = None
        real_organization = catalog_service.get_catalog_organization_id(catalog_id)

    if organization_id is not None and organization_id != real_organization:
        raise _deny(user, real_organization, catalog_id, permission)

    return authorize_organization(user, real_organization, permission, catalog_id=catalog_id, catalog=catalog)
