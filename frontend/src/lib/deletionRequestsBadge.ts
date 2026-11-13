// Indicador de solicitudes de borrado pendientes (menu lateral). Modulo puro (sin React) para probarlo con `npm test`.
//
// Contrato REAL (sin cambios de backend): GET /admin/deletion-requests, solo SUPER_ADMIN, devuelve `{ total, data }` con los catalogos INACTIVOS que tienen el borrado solicitado y aun no
// se aprobo ni se rechazo (`activo = FALSE AND borrado_solicitado = TRUE`). Es la misma lista que muestra /deletion-requests, asi que el numero y la pagina siempre coinciden. Una solicitud
// aprobada se elimina del catalogo; una rechazada limpia la solicitud: ninguna de las dos se cuenta.

// Algo cambio (se creo, aprobo o rechazo una solicitud): el menu vuelve a leer el conteo.
export const DELETION_REQUESTS_CHANGED_EVENT = "catalog-manager-deletion-requests-changed";

// Releer al volver a la pestaña no puede ser agresivo: como maximo una lectura por ventana.
export const DELETION_REQUESTS_MIN_REFETCH_MS = 30_000;

// Mas alla de este numero el badge muestra «99+» (no desborda el menu).
export const BADGE_MAX_VISIBLE = 99;

// Mismo criterio que el enlace del menu y que el backend (`require_super_admin`).
export function canSeeDeletionRequests(appUser: { is_super_admin?: boolean } | null | undefined): boolean {
  return appUser?.is_super_admin === true;
}

// Conteo de pendientes a partir de la respuesta del backend; null si no es utilizable (el menu no inventa un numero).
export function pendingCountFrom(body: unknown): number | null {
  if (typeof body !== "object" || body === null) {
    return null;
  }

  const { total, data } = body as { total?: unknown; data?: unknown };

  if (typeof total === "number" && Number.isInteger(total) && total >= 0) {
    return total;
  }

  return Array.isArray(data) ? data.length : null;
}

// Con 0 (o sin dato) no se dibuja nada.
export function shouldShowBadge(count: number | null | undefined): count is number {
  return typeof count === "number" && count > 0;
}

export function badgeText(count: number): string {
  return count > BADGE_MAX_VISIBLE ? `${BADGE_MAX_VISIBLE}+` : String(count);
}

// El estado no depende solo del color: el texto accesible dice cuantas hay.
export function badgeAriaLabel(count: number): string {
  return count === 1 ? "1 solicitud de borrado pendiente" : `${count} solicitudes de borrado pendientes`;
}

// Nombre accesible del enlace del menu con o sin pendientes.
export function navLabel(label: string, count: number | null | undefined): string {
  return shouldShowBadge(count) ? `${label}, ${badgeAriaLabel(count)}` : label;
}

// ¿Toca releer? Hay un dato previo reciente y no es una invalidacion explicita: se omite la lectura.
export function shouldRefetch(input: { lastFetchedAt: number | null; now: number; force: boolean }): boolean {
  if (input.force || input.lastFetchedAt === null) {
    return true;
  }

  return input.now - input.lastFetchedAt >= DELETION_REQUESTS_MIN_REFETCH_MS;
}

// Las mutaciones (solicitar, aprobar, rechazar) avisan al menu. Fuera del navegador no hace nada.
export function notifyDeletionRequestsChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(DELETION_REQUESTS_CHANGED_EVENT));
  }
}
