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

Segundo nivel (catalogo): SUPER_ADMIN y ADMIN (de esa organizacion) llegan a todos los catalogos de la organizacion; VIEWER y EDITOR solo a los
asignados (`user["catalog_grants"]`, ya filtrado por AuthService: vinculo VIEWER/EDITOR activo en esa organizacion, organizacion y catalogo activos
y coherentes). El catalogo siempre se contrasta con SU organizacion real. Esto NO cambia la matriz de permisos por rol: solo la limita por catalogo.
Un catalogo no asignado responde 403 con codigo CATALOG_ACCESS_DENIED (distinto de ACCESS_NOT_AUTHORIZED: el usuario sigue dentro de la plataforma).

Los rechazos de usuarios AUTENTICADOS se auditan (A-16) con un evento normalizado, limitado a uno cada 5 minutos
por usuario/recurso/permiso para que un cliente insistente no genere escrituras ilimitadas en BigQuery.
"""

from dataclasses import dataclass
from enum import Enum

from fastapi import HTTPException

from app.services.audit_service import AuditAction, Outcome, audit_service
from app.services.catalog_service import catalog_service
from app.utils import perf
from app.utils.ops_events import OpsEvent, Severity, emit
from app.utils.rate_limit import rate_limiter

MSG_DENIED = "No tienes permiso para esta accion en esta organizacion"

# 403 de un catalogo concreto: la sesion sigue valida (a diferencia de ACCESS_NOT_AUTHORIZED, que saca al usuario de la plataforma).
CODE_CATALOG_ACCESS_DENIED = "CATALOG_ACCESS_DENIED"
MSG_CATALOG_DENIED = "No tienes acceso a este catalogo"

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
    VIEW_HISTORY = "VIEW_HISTORY"        # versiones anteriores de un historico: consultarlas y exportarlas (el estado actual y las bajas vigentes son READ)


_VIEWER = frozenset({Permission.READ, Permission.EXPORT})
_EDITOR = _VIEWER | {Permission.WRITE_RECORDS, Permission.IMPORT_RECORDS, Permission.UPLOAD_IMAGE}
_ADMIN = _EDITOR | {Permission.IMPORT_FILE, Permission.MANAGE_FIELDS, Permission.MANAGE_CATALOG, Permission.VIEW_HISTORY}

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


CATALOG_SCOPED_ROLES = frozenset({Role.VIEWER.value, Role.EDITOR.value})


def catalog_scope(user: dict, organization_id: str) -> set[str] | None:
    """Catalogos de la organizacion que el usuario puede usar: None = todos (SUPER_ADMIN, ADMIN); un conjunto = solo esos (VIEWER, EDITOR;
    vacio si no tiene ninguno o no tiene rol alli)."""

    role = role_for(user, organization_id)

    if role in (SUPER_ADMIN, Role.ADMIN.value):
        return None

    if role in CATALOG_SCOPED_ROLES:
        return {
            grant["catalogo_id"]
            for grant in user.get("catalog_grants") or []
            if grant.get("organizacion_id") == organization_id and grant.get("catalogo_id")
        }

    return set()


def visible_organization_ids(user: dict) -> set[str] | None:
    """Organizaciones que el usuario ve: None = todas (SUPER_ADMIN). ADMIN: las suyas; VIEWER/EDITOR: solo donde tienen >= 1 catalogo asignado."""

    if user.get("is_super_admin"):
        return None

    candidates = {a.get("organizacion_id") for a in user.get("roles", []) if a.get("organizacion_id")}

    return {org for org in candidates if catalog_scope(user, org) is None or catalog_scope(user, org)}


def administrable_organization_ids(user: dict) -> set[str] | None:
    """Organizaciones cuyos accesos puede administrar el usuario: None = todas (SUPER_ADMIN); si no, solo donde es ADMIN activo.
    Se calcula con los roles que resolvio el backend; nunca con lo que mande el cliente."""

    if user.get("is_super_admin") is True:
        return None

    candidates = {a.get("organizacion_id") for a in user.get("roles", []) if a.get("organizacion_id")}

    return {org for org in candidates if role_for(user, org) == Role.ADMIN.value}


def can_manage_access(user: dict) -> bool:
    scope = administrable_organization_ids(user)

    return scope is None or bool(scope)


def _deny(
    user: dict,
    organization_id: str,
    catalog_id: str | None,
    permission: Permission,
    *,
    code: str | None = None,
) -> HTTPException:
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

    if code is not None:
        return HTTPException(status_code=403, detail={"code": code, "message": MSG_CATALOG_DENIED})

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

    # VIEWER/EDITOR sin ningun catalogo asignado en la organizacion: para ellos esa organizacion no existe (tampoco aparece en el listado).
    if role in CATALOG_SCOPED_ROLES and not catalog_scope(user, organization_id):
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

    with perf.span(perf.CAT_AUTH, "authorize_catalog_lookup"):
        if load_catalog:
            catalog = catalog_service.get_catalog(catalog_id)          # 404 si no existe
            real_organization = catalog["organizacion_id"]
        else:
            catalog = None
            real_organization = catalog_service.get_catalog_organization_id(catalog_id)

    if organization_id is not None and organization_id != real_organization:
        raise _deny(user, real_organization, catalog_id, permission)

    context = authorize_organization(user, real_organization, permission, catalog_id=catalog_id, catalog=catalog)

    if context.role in CATALOG_SCOPED_ROLES and catalog_id not in catalog_scope(user, real_organization):
        raise _deny(user, real_organization, catalog_id, permission, code=CODE_CATALOG_ACCESS_DENIED)

    return context
