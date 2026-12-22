// En producción React oculta el mensaje de los errores del servidor (error #441): a la pantalla de error solo llega
// `digest`, que Next respeta si el error ya lo trae. Por eso el estado HTTP viaja ahí, sin ningún dato de la respuesta.
// Módulo puro (sin imports) para probarlo con `npm test`.

const DIGEST = /^api-(\d{3})-/;

/** `digest` con el estado HTTP y un sufijo único para localizar la línea en el log del servidor. */
export const apiErrorDigest = (status: number, suffix: string) => `api-${status}-${suffix}`;

/** Estado HTTP de un fallo de `apiGet` visto desde una pantalla de error, o null. */
export function apiErrorStatus(error: { message?: string; digest?: string }): string | null {
  return error.digest?.match(DIGEST)?.[1] ?? error.message?.match(/Error API: (\d{3})/)?.[1] ?? null;
}
