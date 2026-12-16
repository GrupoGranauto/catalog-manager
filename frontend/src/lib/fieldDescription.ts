// Descripcion funcional de un campo (la ven todos los roles con el icono de informacion; solo ADMIN y SUPER_ADMIN la editan). Modulo puro.
export const MAX_FIELD_DESCRIPTION = 300;

export const MSG_DESCRIPTION_FAILED = "Los cambios del campo se guardaron, pero no se pudo guardar la descripción. Inténtalo de nuevo.";

export function descriptionPath(catalogId: string, fieldId: string): string {
  return `/catalogs/${encodeURIComponent(catalogId)}/fields/${encodeURIComponent(fieldId)}/description`;
}

export function descriptionChanged(original: string | null | undefined, current: string): boolean {
  return (original ?? "").trim() !== current.trim();
}

export function descriptionRemaining(current: string): number {
  return MAX_FIELD_DESCRIPTION - current.length;
}
