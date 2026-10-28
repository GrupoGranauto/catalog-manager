// Menu lateral (solo presentacion): preferencia de colapso y catalogos del submenu. Modulo puro (sin React) para probarlo con `npm test`.
//
// Los catalogos del submenu son los MISMOS que ya devuelve GET /catalogs?organization_id=...&activo=true a la pagina de la organizacion (el backend ya filtra por rol): aqui solo se
// conservan id y nombre, en el mismo orden. Nada de esto decide permisos.

export const SIDEBAR_COLLAPSED_KEY = "catalog-manager-sidebar-collapsed";
export const SIDEBAR_COLLAPSED_EVENT = "catalog-manager-sidebar-changed";

// Una organización se creó o editó (p. ej. sus colores): el menú lateral vuelve a leer GET /organizations.
export const ORGANIZATIONS_CHANGED_EVENT = "catalog-manager-organizations-changed";

export const SIDEBAR_EXPANDED_WIDTH = "w-60"; // 240 px (AI DS: ai-sidebar-expanded)
export const SIDEBAR_COLLAPSED_WIDTH = "w-[68px]";

export interface SidebarCatalog {
  catalogo_id: string;
  nombre: string;
}

export function parseCollapsed(value: string | null | undefined): boolean {
  return value === "1";
}

// AI DS (Sidebar): de 1024 a 1279 px el menú arranca colapsado (68 px) y desde 1280 px expandido. Solo cuenta si la persona nunca eligió: una preferencia guardada manda siempre.
export const SIDEBAR_AUTO_COLLAPSE_BELOW = 1280;

export function resolveCollapsed(stored: string | null | undefined, viewportWidth: number): boolean {
  if (stored === "1" || stored === "0") {
    return stored === "1";
  }

  return viewportWidth < SIDEBAR_AUTO_COLLAPSE_BELOW;
}

export function serializeCollapsed(collapsed: boolean): string {
  return collapsed ? "1" : "0";
}

// Solo id y nombre, en el orden recibido (no hay un segundo criterio de orden).
export function toSidebarCatalogs(list: readonly { catalogo_id: string; nombre: string }[]): SidebarCatalog[] {
  return list.map(({ catalogo_id, nombre }) => ({ catalogo_id, nombre }));
}

// Misma ruta que usan las tarjetas de la pagina de la organizacion.
export function catalogHref(organizationId: string, catalogId: string): string {
  return `/organizations/${organizationId}/catalogs/${catalogId}`;
}

// ¿Hay un catalogo abierto en la ruta? Entonces el grupo «Catalogos» se despliega solo.
export function shouldAutoExpandCatalogs(catalogId: string | null): boolean {
  return catalogId !== null;
}

// Iniciales para el avatar del menu colapsado (mismo criterio que OrgAvatar).
export function initialsOf(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);

  if (words.length === 0) {
    return "?";
  }

  return words.length === 1 ? words[0].slice(0, 2).toUpperCase() : (words[0][0] + words[1][0]).toUpperCase();
}
