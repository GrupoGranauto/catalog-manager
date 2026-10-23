"""Acceso efectivo a la plataforma: la unica regla que decide si una identidad YA validada puede usar Catalog Manager.

Una identidad correcta (Firebase + Google + dominio permitido + usuario registrado y activo) NO basta: el dominio solo dice que el correo
es elegible para autenticarse; la autorizacion viene de Catalog Manager. `AuthService.resolve_current_user` llama a
`has_platform_access` con el usuario ya resuelto (roles de organizaciones ACTIVAS), de modo que toda ruta protegida pasa por esta regla y
ninguna ruta repite su propio `if not organizaciones`.

Regla vigente:

  SUPER_ADMIN                                       -> acceso (lista SUPER_ADMIN_EMAILS; no necesita filas en usuario_organizacion)
  VIEWER / EDITOR / ADMIN en >= 1 organizacion activa -> acceso
  cualquier otro caso                                -> sin acceso (403 ACCESS_NOT_AUTHORIZED)

Evolucion prevista (NO activa todavia): VIEWER y EDITOR ademas necesitaran >= 1 catalogo autorizado (tabla de catalogos por usuario, fase siguiente); ADMIN y SUPER_ADMIN
no. Ese cambio vive solo en `_role_grants_access`.
"""

PLATFORM_ROLES = frozenset({"VIEWER", "EDITOR", "ADMIN"})


def _role_grants_access(role: str, user: dict, organization_id: str) -> bool:
    # Punto de extension: aqui se exigira el catalogo autorizado para VIEWER/EDITOR. Hoy basta con un rol vigente.
    return role in PLATFORM_ROLES


def has_platform_access(user: dict) -> bool:
    """True si el usuario ya resuelto puede entrar. `user["roles"]` solo trae organizaciones activas con vinculo activo."""

    if user.get("is_super_admin") is True:
        return True

    for assignment in user.get("roles") or []:
        organization_id = assignment.get("organizacion_id")
        role = str(assignment.get("rol") or "").upper()

        if organization_id and _role_grants_access(role, user, organization_id):
            return True

    return False
