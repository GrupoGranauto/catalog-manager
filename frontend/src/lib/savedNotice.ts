// Confirmacion de guardado que sobrevive a la navegacion interna: la deja el formulario y la muestra la lista del catalogo, una sola vez. Solo memoria del navegador.

export const SAVED_EVENT = "catalog-manager:record-saved";

let pending: { catalogId: string; text: string } | null = null;

export function announceSaved(catalogId: string, text: string): void {
  pending = { catalogId, text };
  window.dispatchEvent(new Event(SAVED_EVENT));
}

export function takeSaved(catalogId: string): string | null {
  if (pending?.catalogId !== catalogId) {
    return null;
  }

  const { text } = pending;

  pending = null;

  return text;
}
