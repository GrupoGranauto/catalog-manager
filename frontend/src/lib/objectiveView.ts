// UX-OBJETIVOS: reglas PURAS de la vista de consulta (solo lectura). Sin React ni red, para probarlas con `npm test`.
import { formatDecimal, parseDecimal, total, type Configuration, type Period, type Total } from "./objectivePlans";

// Una cifra publicada con los nombres que tenia cada punto al publicarse; el valor `null` es una version anulada (no es un cero).
export interface ViewCell {
  members: string[];
  memberLabels: (string | null)[];
  indicator: string;
  indicatorLabel: string | null;
  value: string | null;
}

export interface ViewColumn { key: string; label: string; additive: boolean }
export interface ViewRow { id: string; members: string[]; labels: string[]; values: Record<string, string> }
export interface ViewTable { columns: ViewColumn[]; rows: ViewRow[] }

export const displayValue = (value: string | null): string | null => {
  const parsed = value === null ? null : parseDecimal(value);

  return parsed === null ? value : formatDecimal(parsed);
};

// Filas y columnas salen de la configuracion del bloque y de lo publicado: nada de agencias, marcas ni indicadores fijos.
export function buildTable(configuration: Configuration, blockKey: string, cells: readonly ViewCell[]): ViewTable {
  const configured = configuration.blocks.find((block) => block.key === blockKey)?.indicators ?? [];
  const keys = [...new Set([...configured, ...cells.map((cell) => cell.indicator)])];
  const columns = keys.map((key) => {
    const indicator = configuration.indicators.find((item) => item.key === key);
    const frozen = cells.find((cell) => cell.indicator === key && cell.indicatorLabel)?.indicatorLabel;

    // Solo se suman cantidades: un porcentaje (o un indicador que ya no se conoce) no tiene total.
    return { key, label: frozen ?? indicator?.label ?? key, additive: indicator !== undefined && indicator.value_type !== "porcentaje" };
  });
  const rows = new Map<string, ViewRow>();

  for (const cell of cells) {
    const id = JSON.stringify(cell.members);
    const row = rows.get(id) ?? { id, members: cell.members, labels: cell.members.map((member, index) => cell.memberLabels[index] ?? member), values: {} };
    const value = displayValue(cell.value);

    if (value !== null) row.values[cell.indicator] = value;
    rows.set(id, row);
  }

  return { columns, rows: [...rows.values()].sort((a, b) => a.labels.join(" ").localeCompare(b.labels.join(" "), "es")) };
}

// Opciones de filtro de la dimension `index`, tomadas de lo que hay en la tabla.
export function memberOptions(rows: readonly { members: string[]; labels: string[] }[], index: number): { key: string; label: string }[] {
  const found = new Map<string, string>();

  for (const row of rows) found.set(row.members[index], row.labels[index]);

  return [...found].map(([key, label]) => ({ key, label })).sort((a, b) => a.label.localeCompare(b.label, "es"));
}

// `filters[i]` vacio = todos.
export const matches = (members: readonly string[], filters: readonly string[]): boolean => filters.every((filter, index) => !filter || members[index] === filter);

export const columnTotal = (rows: readonly ViewRow[], column: ViewColumn): Total | null => (column.additive ? total(rows.map((row) => row.values[column.key])) : null);

export const sortPeriods = (periods: readonly Period[]): Period[] => [...periods].sort((a, b) => a.start.localeCompare(b.start) || a.end.localeCompare(b.end));

// El periodo del calendario del plan que ya empezo mas recientemente (`today` = "AAAA-MM-DD"); si ninguno, el primero.
export function defaultPeriod(periods: readonly Period[], today: string): string {
  const sorted = sortPeriods(periods);

  return (sorted.filter((period) => period.start <= today).pop() ?? sorted[0])?.key ?? "";
}

// Nombre congelado en una fila de historial: la instantanea es el JSON guardado al publicar.
export function snapshotLabel(snapshot: string | null | undefined): string | null {
  try {
    const label = (JSON.parse(snapshot ?? "") as { presentacion?: unknown }).presentacion;

    return typeof label === "string" ? label : null;
  } catch {
    return null;
  }
}

export type PeriodStatus = "Cerrado" | "En curso" | "Por iniciar";

// `closed` lo calcula el servidor; las fechas solo distinguen un periodo que aun no empieza.
export const periodStatus = (period: Period, today: string): PeriodStatus => (period.closed ? "Cerrado" : period.start > today ? "Por iniciar" : "En curso");

// Que acciones del plan se ofrecen: las mismas puertas de la pantalla del plan (el servidor vuelve a comprobar cada peticion).
export function planActions(capabilities: readonly string[]): { open: string | null; configure: boolean } {
  const works = ["publicar", "aprobar", "anular", "corregir_cerrado"].some((item) => capabilities.includes(item));

  return { open: capabilities.includes("capturar") ? "Capturar objetivos" : works ? "Abrir plan" : null, configure: capabilities.includes("configurar") };
}
