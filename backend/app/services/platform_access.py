"""Acceso efectivo a la plataforma: la unica regla que decide si una identidad YA validada puede usar Catalog Manager.

Una identidad correcta (Firebase + Google + dominio permitido + usuario registrado y activo) NO basta: el dominio solo dice que el correo
es elegible para autenticarse; la autorizacion viene de Catalog Manager. `AuthService.resolve_current_user` llama a
`has_platform_access` con el usuario ya resuelto (roles de organizaciones ACTIVAS y catalogos efectivamente autorizados), de modo que toda
ruta protegida pasa por esta regla y ninguna ruta repite su propio `if not organizaciones`.

Regla vigente:

  SUPER_ADMIN                                                 -> acceso (lista SUPER_ADMIN_EMAILS; sin filas en las tablas de acceso)
  ADMIN en >= 1 organizacion activa                           -> acceso (todos los catalogos de su organizacion; no necesita asignaciones)
  VIEWER / EDITOR en una organizacion activa donde ademas
  tiene >= 1 catalogo activo autorizado                       -> acceso
  cualquier otro caso (p. ej. VIEWER/EDITOR sin catalogos)    -> sin acceso (403 ACCESS_NOT_AUTHORIZED)

Un catalogo autorizado nunca sustituye un rol de organizacion: `user["catalog_grants"]` ya llega filtrado por AuthService (vinculo activo
VIEWER/EDITOR en esa organizacion, organizacion y catalogo activos y coherentes entre si).
"""

PLATFORM_ROLES = frozenset({"VIEWER", "EDITOR", "ADMIN"})
CATALOG_SCOPED_ROLES = frozenset({"VIEWER", "EDITOR"})


def _role_grants_access(role: str, user: dict, organization_id: str) -> bool:
    if role == "ADMIN":
        return True

    if role in CATALOG_SCOPED_ROLES:
        return any(
            grant.get("organizacion_id") == organization_id and grant.get("catalogo_id")
            for grant in user.get("catalog_grants") or []
        )

    return False


def has_platform_access(user: dict) -> bool:
    """True si el usuario ya resuelto puede entrar. `user["roles"]` solo trae organizaciones activas con vinculo activo."""

    if user.get("is_super_admin") is True:
        return True

    for assignment in user.get("roles") or []:
        organization_id = assignment.get("organizacion_id")
        role = str(assignment.get("rol") or "").upper()

        if organization_id and role in PLATFORM_ROLES and _role_grants_access(role, user, organization_id):
            return True

    return False
