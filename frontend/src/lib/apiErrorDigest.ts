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

/**
 * Qué estado propio tiene la pantalla de registros ante un fallo de su lectura. Solo un 404 es «la tabla aún no se ha creado» (lo responde la API) y solo un 409 es «la vista
 * está desactualizada». `null`: cualquier otro fallo (403, 429, 500, red) va a la pantalla de error, que permite reintentar; nunca se ofrece crear una tabla por un fallo pasajero.
 */
export function recordsReadState(error: unknown): "tableMissing" | "viewStale" | null {
  const status = error instanceof Error ? apiErrorStatus(error) : null;

  return status === "404" ? "tableMissing" : status === "409" ? "viewStale" : null;
}
