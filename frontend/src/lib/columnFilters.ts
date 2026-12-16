export interface ColumnFilter {
  field: string;
  from?: string;
  to?: string;
  min?: string;
  max?: string;
  value?: string;
  // Lista blanca de valores exactos (como el filtro de cabecera de Excel).
  // undefined = sin restricción; [] = no mostrar nada.
  values?: string[];
  // CAT-LOOKUP: en un campo REFERENCIA el filtro actua sobre la PRESENTACION (el nombre que ve el usuario) y no sobre la llave.
  by?: "presentacion";
}

export interface FilterableColumn {
  nombre_campo: string;
  etiqueta: string;
  // Funcion convencional (estatus, fecha de baja, foto): VIEWER y EDITOR reciben un alias en `nombre_campo`.
  funcion?: "estatus" | "fecha_baja" | "foto" | null;
  tipo: string;
  // Campo calculado: se exporta como valor final pero no es importable.
  calculado?: boolean;
  // Campo REFERENCIA: sus filtros y valores distintos son los de la presentacion (siempre texto).
  es_referencia?: boolean;
}

export interface DistinctValue {
  key: string;
  label: string;
  count: number;
}

export const DATE_TYPES = ["DATE", "DATETIME", "TIMESTAMP"];
export const NUMBER_TYPES = ["INT64", "NUMERIC"];

export function isFilterActive(filter: ColumnFilter): boolean {
  return Boolean(
    filter.from ||
      filter.to ||
      filter.min ||
      filter.max ||
      filter.value ||
      filter.values !== undefined
  );
}

// Máximo de valores elegibles por filtro de columna (MAX_FILTER_VALUES del
// backend). Más allá, el servidor responde 400: hay que usar el filtro de texto.
export const MAX_FILTER_VALUES = 200;

export function keyLabel(key: string, tipo: string): string {
  if (key === "") {
    return "(Vacíos)";
  }

  if (tipo.toUpperCase() === "BOOL") {
    return key === "true" ? "Sí" : "No";
  }

  return key;
}

// Valores distintos que devuelve el servidor (GET .../records/distinct), listos
// para mostrarse: vacíos al final, números por valor y texto en orden natural.
// El servidor calcula la clave de cada celda (cell_key); el cliente ya no ve
// toda la tabla.
export function toDistinctValues(
  values: { key: string; count: number }[],
  tipo: string
): DistinctValue[] {
  const numeric = NUMBER_TYPES.includes(tipo.toUpperCase());

  return values
    .map(({ key, count }) => ({ key, label: keyLabel(key, tipo), count }))
    .sort((a, b) => {
      if (a.key === "") return 1;
      if (b.key === "") return -1;

      if (numeric) {
        return Number(a.key) - Number(b.key);
      }

      return a.key.localeCompare(b.key, "es", { numeric: true });
    });
}

// La búsqueda y los filtros ya NO se aplican aquí: se envían al servidor, que
// los ejecuta en BigQuery antes de paginar (ver RecordsTable).

export function describeFilter(
  filter: ColumnFilter,
  column: FilterableColumn
): string {
  const parts: string[] = [];

  if (filter.from || filter.to) {
    parts.push(`${filter.from || "…"} → ${filter.to || "…"}`);
  }

  if (filter.min || filter.max) {
    parts.push(`${filter.min || "…"} a ${filter.max || "…"}`);
  }

  if (filter.value) {
    parts.push(`contiene "${filter.value}"`);
  }

  if (filter.values !== undefined) {
    parts.push(
      filter.values.length === 1
        ? `= ${keyLabel(filter.values[0], column.tipo)}`
        : `${filter.values.length} valores`
    );
  }

  return `${column.etiqueta}: ${parts.join(" · ")}`;
}

// Texto breve de un filtro activo para su chip (AI DS FilterBar): «Estado: 2», «Marca: Toyota», «Monto: 10 – 50», «Fecha: 2026-01-01 – …». Módulo puro: solo presentación, no cambia el filtro.
export function filterChipLabel(filter: ColumnFilter, etiqueta: string, tipo: string): string {
  if (filter.values !== undefined) {
    return filter.values.length === 1 ? `${etiqueta}: ${keyLabel(filter.values[0], tipo)}` : `${etiqueta}: ${filter.values.length}`;
  }

  if (filter.value) {
    return `${etiqueta}: “${filter.value}”`;
  }

  if (filter.from || filter.to) {
    return `${etiqueta}: ${filter.from || "…"} – ${filter.to || "…"}`;
  }

  if (filter.min || filter.max) {
    return `${etiqueta}: ${filter.min || "…"} – ${filter.max || "…"}`;
  }

  return etiqueta;
}
