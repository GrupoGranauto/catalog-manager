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
}

export interface FilterableColumn {
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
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

// Texto canónico de una celda. Debe coincidir con cell_key() de
// backend/app/services/catalog_export_service.py: es lo que se compara contra
// los valores elegidos, tanto en pantalla como al exportar.
export function cellKey(raw: unknown, tipo: string): string {
  if (raw === null || raw === undefined || raw === "") {
    return "";
  }

  if (typeof raw === "boolean") {
    return raw ? "true" : "false";
  }

  const upper = tipo.toUpperCase();

  if (DATE_TYPES.includes(upper)) {
    return String(raw).slice(0, 10);
  }

  if (NUMBER_TYPES.includes(upper)) {
    const number = Number(raw);

    return Number.isNaN(number) ? String(raw) : String(number);
  }

  return String(raw);
}

export function keyLabel(key: string, tipo: string): string {
  if (key === "") {
    return "(Vacíos)";
  }

  if (tipo.toUpperCase() === "BOOL") {
    return key === "true" ? "Sí" : "No";
  }

  return key;
}

export function distinctValues(
  records: Record<string, unknown>[],
  field: string,
  tipo: string
): DistinctValue[] {
  const counts = new Map<string, number>();

  for (const record of records) {
    const key = cellKey(record[field], tipo);

    counts.set(key, (counts.get(key) || 0) + 1);
  }

  const numeric = NUMBER_TYPES.includes(tipo.toUpperCase());

  return Array.from(counts.entries())
    .map(([key, count]) => ({ key, label: keyLabel(key, tipo), count }))
    .sort((a, b) => {
      if (a.key === "") return 1;
      if (b.key === "") return -1;

      if (numeric) {
        return Number(a.key) - Number(b.key);
      }

      return a.key.localeCompare(b.key, "es", { numeric: true });
    });
}

// Misma semántica que CatalogExportService.apply_filters del backend:
// fechas por día calendario (ambos extremos incluidos), números por rango,
// Sí/No exacto, texto "contiene" sin distinguir mayúsculas, lista de valores
// elegidos, y una celda vacía nunca cumple un rango/“contiene” activo.
export function applyColumnFilters(
  records: Record<string, unknown>[],
  columns: FilterableColumn[],
  filters: ColumnFilter[]
): Record<string, unknown>[] {
  const active = filters.filter(isFilterActive);

  if (active.length === 0) {
    return records;
  }

  return records.filter((record) =>
    active.every((filter) => {
      const column = columns.find((c) => c.nombre_campo === filter.field);

      if (!column) {
        return true;
      }

      const raw = record[filter.field];
      const tipo = column.tipo.toUpperCase();

      if (filter.values !== undefined) {
        if (!filter.values.includes(cellKey(raw, tipo))) {
          return false;
        }
      }

      const hasBounds = Boolean(
        filter.from || filter.to || filter.min || filter.max || filter.value
      );

      if (!hasBounds) {
        return true;
      }

      if (raw === null || raw === undefined || raw === "") {
        return false;
      }

      if (DATE_TYPES.includes(tipo)) {
        const day = String(raw).slice(0, 10);

        if (filter.from && day < filter.from) return false;
        if (filter.to && day > filter.to) return false;

        return true;
      }

      if (NUMBER_TYPES.includes(tipo)) {
        const number = Number(raw);

        if (Number.isNaN(number)) return false;
        if (filter.min && number < Number(filter.min)) return false;
        if (filter.max && number > Number(filter.max)) return false;

        return true;
      }

      if (tipo === "BOOL") {
        return true;
      }

      if (!filter.value) return true;

      return String(raw).toLowerCase().includes(filter.value.toLowerCase());
    })
  );
}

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
