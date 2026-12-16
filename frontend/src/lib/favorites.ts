// Peticiones del cliente para favoritos y uso de catalogos (sin React: se prueban con `npm test`). El backend autoriza cada una; aqui solo se arma la llamada.

export function favoritePath(organizationId: string, catalogId: string): string {
  return `/organizations/${encodeURIComponent(organizationId)}/favorites/${encodeURIComponent(catalogId)}`;
}

export function usagePath(organizationId: string, catalogId: string): string {
  return `/organizations/${encodeURIComponent(organizationId)}/catalogs/${encodeURIComponent(catalogId)}/usage`;
}

export function favoriteMethod(makeFavorite: boolean): "POST" | "DELETE" {
  return makeFavorite ? "POST" : "DELETE";
}

export const FAVORITE_UNAVAILABLE = "Los favoritos todavía no están disponibles.";
export const FAVORITE_FAILED = "No se pudo actualizar el favorito. Inténtalo de nuevo.";

// 409: el servidor ya explica el limite (maximo cinco por organizacion); se muestra su texto, o este si no llega.
export const FAVORITE_LIMIT_REACHED = "Puedes fijar hasta 5 catálogos favoritos. Quita uno para agregar otro.";

export function favoriteLabel(name: string, isFavorite: boolean): string {
  return isFavorite ? `Quitar ${name} de favoritos` : `Marcar ${name} como favorito`;
}
