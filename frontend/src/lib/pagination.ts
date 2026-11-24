// Paginación (AI DS Pagination): páginas visibles y texto del rango. Módulo puro (sin React) para probarlo con `npm test`.

export type PageItem = number | "gap";

// Hasta 7 elementos (números y huecos «…»): 1 … p-1 p p+1 … N. Con 7 páginas o menos se muestran todas; cerca de los extremos se muestran 5 números seguidos más el hueco y el otro extremo.
export function pageItems(page: number, totalPages: number): PageItem[] {
  const total = Math.max(1, Math.floor(totalPages));
  const current = Math.min(Math.max(1, Math.floor(page)), total);

  if (total <= 7) {
    return Array.from({ length: total }, (_, index) => index + 1);
  }

  if (current <= 4) {
    return [1, 2, 3, 4, 5, "gap", total];
  }

  if (current >= total - 3) {
    return [1, "gap", total - 4, total - 3, total - 2, total - 1, total];
  }

  return [1, "gap", current - 1, current, current + 1, "gap", total];
}

interface RangeInput {
  page: number;
  pageSize: number;
  total: number;
  // Filas realmente mostradas en esta página (la última puede traer menos que `pageSize`).
  shown: number;
  singular: string;
  plural: string;
  format?: (value: number) => string;
}

// «1–25 de 87 usuarios». Sin filas o con una sola: «0 usuarios» / «1 usuario». La unidad la pone el consumidor.
export function rangeLabel({ page, pageSize, total, shown, singular, plural, format = String }: RangeInput): string {
  if (total === 0 || shown === 0) {
    return total === 1 ? `1 ${singular}` : `${format(total)} ${plural}`;
  }

  if (total === 1) {
    return `1 ${singular}`;
  }

  const start = (page - 1) * pageSize + 1;

  return `${format(start)}–${format(start + shown - 1)} de ${format(total)} ${plural}`;
}
