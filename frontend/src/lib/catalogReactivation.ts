// Reactivar un catálogo y, solo después de que el backend lo confirme, refrescar el submenú lateral. Módulo puro (sin React) para probarlo con `npm test`.
//
// El backend sigue siendo la fuente de verdad: no se inserta nada en el menú antes de la respuesta, y si la reactivación falla el menú no se toca.

import { userDetail } from "./friendlyMessages.ts";

export const MSG_REACTIVATE_FAILED = "No se pudo reactivar el catálogo";

export interface ReactivationResponse {
  ok: boolean;
  json: () => Promise<{ detail?: string }>;
}

// `send` hace la petición de reactivación ya existente; `refreshSidebarCatalogs` vuelve a leer los catálogos activos (una sola vez, solo tras el éxito).
// Un fallo del refresco no revierte ni rompe la reactivación: el menú se recupera en la siguiente carga normal.
export async function reactivateCatalog(
  send: () => Promise<ReactivationResponse>,
  refreshSidebarCatalogs: () => void | Promise<void>
): Promise<void> {
  const response = await send();

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);

    throw new Error(userDetail(errorData?.detail, MSG_REACTIVATE_FAILED));
  }

  try {
    void Promise.resolve(refreshSidebarCatalogs()).catch(() => {});
  } catch {
    // El refresco es secundario.
  }
}
