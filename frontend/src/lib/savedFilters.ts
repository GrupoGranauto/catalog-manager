// Conjuntos de filtros guardados (predeterminado del catalogo y personales). Modulo puro: que se guarda, que se puede aplicar hoy y cual es el predeterminado. El backend valida y autoriza.
import type { RecordState } from "./catalogVigencia";
import type { ColumnFilter } from "./columnFilters";

export interface ViewDefinition {
  search: string;
  filters: ColumnFilter[];
  // Solo catalogos que conservan bajas.
  estado?: RecordState;
}

export interface SavedSet {
  id: string;
  name: string;
  default: boolean;
  definition: ViewDefinition;
}

export interface SavedSetsResponse {
  // false mientras el catalogo de metadata no tenga la tabla: la funcion no se ofrece.
  available: boolean;
  catalog_default: SavedSet | null;
  sets: SavedSet[];
}

export interface TableView {
  search: string;
  filters: ColumnFilter[];
  recordState: RecordState;
}

export function currentDefinition(view: TableView, retains: boolean): ViewDefinition {
  return { search: view.search.trim(), filters: view.filters, ...(retains ? { estado: view.recordState } : {}) };
}

// Lo que se puede aplicar HOY: un filtro de un campo que ya no existe se omite (el servidor rechazaria toda la lista) y se informa.
export function applicableView(definition: ViewDefinition, fieldNames: string[], retains: boolean): TableView & { omitted: number } {
  const known = new Set(fieldNames);
  const stored = Array.isArray(definition.filters) ? definition.filters : [];
  const filters = stored.filter((filter) => known.has(filter.field));

  return {
    search: typeof definition.search === "string" ? definition.search : "",
    filters,
    recordState: retains && definition.estado ? definition.estado : "activos",
    omitted: stored.length - filters.length,
  };
}

// El que se aplica al abrir y al restablecer: el predeterminado propio y, sin el, el del catalogo.
export function defaultSet(response: SavedSetsResponse | null): SavedSet | null {
  if (!response?.available) {
    return null;
  }

  return response.sets.find((item) => item.default) ?? response.catalog_default;
}

export function isUntouched(view: TableView): boolean {
  return view.search === "" && view.filters.length === 0 && view.recordState === "activos";
}
