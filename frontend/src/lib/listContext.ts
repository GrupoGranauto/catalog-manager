// Contexto de la lista de registros al salir a «Nuevo registro» (pagina completa): pagina y posicion para recuperarlas al volver. Los filtros y la busqueda ya los conserva el ultimo filtro usado.
// Modulo puro: el almacenamiento (sessionStorage) se pasa como argumento para probarlo con `npm test`.

export const RESTORE_PARAM = "restaurar";
export const LIST_CONTEXT_TTL_MS = 30 * 60 * 1000;

export interface ListContext {
  page: number;
  viewKey: string;
  scrollY: number;
  savedAt: number;
}

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

const keyOf = (catalogId: string) => `catalog-manager:list-context:${catalogId}`;

export function saveListContext(store: Store, catalogId: string, patch: Partial<Omit<ListContext, "savedAt">>, now = Date.now()): void {
  try {
    const current = readListContext(store, catalogId, now) ?? { page: 1, viewKey: "", scrollY: 0, savedAt: now };

    store.setItem(keyOf(catalogId), JSON.stringify({ ...current, ...patch, savedAt: now }));
  } catch {
    // Sin almacenamiento disponible: se vuelve a la lista sin recuperar la pagina.
  }
}

function readListContext(store: Store, catalogId: string, now: number): ListContext | null {
  try {
    const parsed = JSON.parse(store.getItem(keyOf(catalogId)) ?? "null") as Partial<ListContext> | null;

    if (
      parsed &&
      Number.isInteger(parsed.page) && (parsed.page as number) >= 1 &&
      typeof parsed.viewKey === "string" &&
      typeof parsed.scrollY === "number" && Number.isFinite(parsed.scrollY) && parsed.scrollY >= 0 &&
      typeof parsed.savedAt === "number" && now - parsed.savedAt <= LIST_CONTEXT_TTL_MS
    ) {
      return parsed as ListContext;
    }
  } catch {
    // Contenido ilegible: se ignora.
  }

  return null;
}

// Lo lee y lo borra: se recupera una sola vez, al volver.
export function takeListContext(store: Store, catalogId: string, now = Date.now()): ListContext | null {
  const value = readListContext(store, catalogId, now);

  try {
    store.removeItem(keyOf(catalogId));
  } catch {
    // Nada que borrar.
  }

  return value;
}

// Direccion del catalogo a la que se vuelve pidiendo recuperar la pagina.
export function withRestore(href: string): string {
  return `${href}${href.includes("?") ? "&" : "?"}${RESTORE_PARAM}=1`;
}
