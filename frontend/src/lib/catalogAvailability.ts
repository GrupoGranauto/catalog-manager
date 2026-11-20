// URL directa de un catalogo que el backend no devuelve (inactivo, inexistente o fuera de alcance). Modulo puro (sin React ni next) para probarlo con `npm test`.
//
// El backend responde 404 "Catalogo no encontrado" tanto para un catalogo INACTIVO como para uno inexistente, antes de autorizar (get_catalog exige `activo`): esa propiedad se conserva y
// nada de aqui la cambia. En produccion Next oculta el mensaje de un error de servidor, asi que el 404 llegaba al navegador como "Ocurrio un error inesperado".
//
// Solo cuando el esquema responde 404 se hace UNA lectura mas: la lista de catalogos INACTIVOS de la organizacion de la URL (el mismo endpoint que usa "Catalogos inactivos", autorizado por el
// backend: READ sobre la organizacion y, para VIEWER/EDITOR, solo los catalogos asignados, que nunca son inactivos). Si el id aparece ahi, el usuario ya podia verlo: se explica que esta inactivo.
// En cualquier otro caso (inexistente, de otra organizacion, sin acceso) la respuesta es la misma pantalla: no se distingue entre ellos. El camino normal (catalogo activo) no hace ninguna lectura extra.

export type CatalogSchemaLookup<TSchema> =
  | { status: "ok"; schema: TSchema }
  | { status: "inactive"; name: string }
  | { status: "unavailable" };

interface CatalogReference {
  catalogo_id: string;
  nombre: string;
}

export interface CatalogLookupDependencies<TSchema> {
  getSchema: (catalogId: string) => Promise<TSchema>;
  getInactiveCatalogs: (organizationId: string) => Promise<{ data: CatalogReference[] }>;
  // Ruta a la que `apiGet` redirige un 403 (sin acceso a la organizacion).
  accessDeniedPath: string;
}

// Resultado de una promesa sin que su rechazo corte un Promise.all: permite esperar a la vez el esquema y otra lectura que tambien falla (404) para un catalogo inactivo.
export type Settled<T> = { ok: true; value: T } | { ok: false; error: unknown };

export function settle<T>(promise: Promise<T>): Promise<Settled<T>> {
  return promise.then(
    (value): Settled<T> => ({ ok: true, value }),
    (error: unknown): Settled<T> => ({ ok: false, error })
  );
}

// Estado HTTP de un error de `apiGet` ("Error API: 404 Not Found"). Un redireccionamiento de Next u otro error no tiene estado.
export function apiErrorStatus(error: unknown): number | null {
  if (!(error instanceof Error)) {
    return null;
  }

  const match = error.message.match(/Error API: (\d{3})/);

  return match ? Number(match[1]) : null;
}

// `redirect()` de Next lanza un error cuyo digest es `NEXT_REDIRECT;<tipo>;<ruta>;<estado>;`.
export function isRedirectTo(error: unknown, path: string): boolean {
  if (typeof error !== "object" || error === null || !("digest" in error)) {
    return false;
  }

  const digest = (error as { digest?: unknown }).digest;

  return typeof digest === "string" && digest.startsWith("NEXT_REDIRECT") && digest.split(";")[2] === path;
}

export function findCatalogById(catalogs: CatalogReference[], catalogId: string): CatalogReference | null {
  return catalogs.find((catalog) => catalog.catalogo_id === catalogId) ?? null;
}

export async function resolveCatalogSchema<TSchema>(
  dependencies: CatalogLookupDependencies<TSchema>,
  organizationId: string,
  catalogId: string
): Promise<CatalogSchemaLookup<TSchema>> {
  try {
    return { status: "ok", schema: await dependencies.getSchema(catalogId) };
  } catch (error) {
    // Solo el 404 se interpreta aqui. Los redireccionamientos (sesion vencida, 403, cuenta no autorizada) y cualquier otro error siguen exactamente su camino de siempre.
    if (apiErrorStatus(error) !== 404) {
      throw error;
    }
  }

  try {
    const inactive = await dependencies.getInactiveCatalogs(organizationId);
    const match = findCatalogById(inactive.data, catalogId);

    return match ? { status: "inactive", name: match.nombre } : { status: "unavailable" };
  } catch (error) {
    // Sin acceso a esa organizacion u organizacion inexistente: misma respuesta que un catalogo inexistente (nunca se revela cual de los casos es).
    if (isRedirectTo(error, dependencies.accessDeniedPath)) {
      return { status: "unavailable" };
    }

    const status = apiErrorStatus(error);

    if (status === 403 || status === 404) {
      return { status: "unavailable" };
    }

    // Un 5xx u otro fallo no se disfraza de "no encontrado": sube al error de la pagina.
    throw error;
  }
}
