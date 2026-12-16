// Navegacion por alcance efectivo (modulo puro, sin React, para probarlo con `npm test`). Nada de esto autoriza: las listas que llegan aqui ya las filtro el backend.
// Cada cuanto, como minimo, se vuelve a preguntar al backend que puede hacer la persona (al navegar o al volver a la pestaña). Coincide con la cache de identidad del backend.
export const SESSION_RECHECK_MS = 60_000;

export function shouldRecheck(lastCheckedAt: number, now: number): boolean {
  return now - lastCheckedAt >= SESSION_RECHECK_MS;
}

interface SessionIdentity {
  usuario_id: string;
  is_super_admin?: boolean;
  roles?: { organizacion_id: string; rol: string }[];
}

// Cambia cuando cambia la persona o lo que puede hacer: entonces las paginas dibujadas por el servidor se vuelven a pedir.
export function sessionSignature(user: SessionIdentity | null | undefined): string | null {
  if (!user) {
    return null;
  }

  const roles = (user.roles ?? []).map((role) => `${role.organizacion_id}:${role.rol}`).sort();

  return [user.usuario_id, user.is_super_admin === true ? "super" : "", ...roles].join("|");
}

// Acceso inicial: solo al abrir la aplicacion en «/». SUPER_ADMIN conserva el inicio general y un enlace directo se respeta.
export function entryNeeded(pathname: string, isSuperAdmin: boolean): boolean {
  return pathname === "/" && !isSuperAdmin;
}

// Una sola organizacion: su Inicio. Varias o ninguna: se queda el selector (nunca entra sola a la ultima usada).
export function entryDestination(organizationIds: readonly string[]): string | null {
  return organizationIds.length === 1 ? organizationHome(organizationIds[0]) : null;
}

// Inicio (dashboard) de una organizacion.
export function organizationHome(organizationId: string): string {
  return `/organizations/${organizationId}/dashboard`;
}

// Analisis y estadisticas de una organizacion.
export function organizationAnalytics(organizationId: string): string {
  return `/organizations/${organizationId}/analytics`;
}

// Acordeon del menu: una organizacion abierta a la vez.
export function toggleOrganization(open: string | null, organizationId: string): string | null {
  return open === organizationId ? null : organizationId;
}
