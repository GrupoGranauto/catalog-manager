// Origen de una pantalla de captura: «Nuevo registro» es una pagina completa y, al guardar o cancelar, vuelve a donde se pidio (resumen, listado de catalogos o catalogo). Modulo puro.
// Solo se acepta una ruta interna de la MISMA organizacion; cualquier otra cosa se ignora (nunca una redireccion abierta).

const MAX_LENGTH = 400;

export function safeReturnTo(value: string | string[] | undefined | null, organizationId: string): string | null {
  const text = Array.isArray(value) ? value[0] : value;

  if (typeof text !== "string" || text.length === 0 || text.length > MAX_LENGTH) {
    return null;
  }

  if (/[\u0000-\u001f\\]/.test(text) || text.includes("//") || text.includes("..") || text.includes("://")) {
    return null;
  }

  const base = `/organizations/${organizationId}`;

  return text === base || text.startsWith(`${base}/`) || text.startsWith(`${base}?`) ? text : null;
}

// Enlace a la pagina completa de alta; `origin` es la pantalla desde la que se pide (omitido: el catalogo mismo).
export function newRecordHref(organizationId: string, catalogId: string, origin?: string): string {
  const href = `/organizations/${organizationId}/catalogs/${catalogId}/new`;

  return origin ? `${href}?volver=${encodeURIComponent(origin)}` : href;
}
