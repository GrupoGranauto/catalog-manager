// CAT-OBJETIVOS (F30/F32): reglas PURAS de la interfaz de planes. Sin React, sin red y sin alias de rutas, para probarlas con `npm test`.
//
// Ocultar o deshabilitar un control NO es autorizacion: el backend vuelve a comprobar cada peticion (contrato: docs/prototipos/cat-objetivos-contrato-api.md). Estas reglas reflejan las
// del modelo (backend/app/services/objective_plan.py) para no ofrecer lo que seria rechazado; no las sustituyen.

export type ValueType = "entero" | "decimal" | "porcentaje" | "importe";
export type Capability = "configurar" | "capturar" | "publicar" | "aprobar" | "anular" | "corregir_cerrado" | "ver";

export const VALUE_TYPE_LABELS: Record<ValueType, string> = { entero: "Entero", decimal: "Decimal", porcentaje: "Porcentaje", importe: "Importe" };
export const GRANTABLE: readonly { key: Capability; label: string }[] = [
  { key: "capturar", label: "Capturar" },
  { key: "publicar", label: "Publicar" },
  { key: "anular", label: "Anular" },
  { key: "corregir_cerrado", label: "Corregir periodos cerrados" },
  { key: "ver", label: "Ver" },
];

export interface Dimension { key: string; label: string; catalog_id: string; label_field_id: string }
export interface Indicator { key: string; label: string; value_type: ValueType; minimum: string | null; maximum: string | null }
export interface Block { key: string; label: string; indicators: string[] }
export interface Reconciliation { indicator: string; block: string; against_block: string; tolerance: string }
export interface Period { key: string; start: string; end: string; calendar_version: string; closed?: boolean }

export interface Configuration {
  version: number;
  dimensions: Dimension[];
  indicators: Indicator[];
  blocks: Block[];
  calendar_version: string;
  calendar_timezone: string;
  approvers: string[];
  reconciliations: Reconciliation[];
  variation_warning: string;
  periods: Period[];
}

export interface PlanDetail {
  plan_id: string;
  nombre: string;
  organizacion_id: string;
  destino: { proyecto: string; dataset: string };
  configuracion: Configuration;
  aprobadores: string[];
  publicacion_habilitada?: boolean;          // interruptor del servidor; ausente = apagado
  capacidades: Capability[];
}

export interface CellKey { period: string; block: string; members: string[]; indicator: string }
export interface CellValue {
  key: CellKey;
  value: string;
  version?: number;
  // Solo en lo publicado: nombres que tenian los puntos, el bloque y el indicador al publicar.
  member_labels?: (string | null)[];
  block_label?: string | null;
  indicator_label?: string | null;
}

export interface BlockState {
  draft_version: number;
  digest: string;
  approved_by: string;
  capturers: string[];
  correction_reason: string;
  reasons: Record<string, string>;
  values: CellValue[];
  published: CellValue[];
}

export interface PlanIssue { code: string; blocking: boolean; cell?: CellKey; indicator?: string; difference?: string }
export interface Member { key: string; label: string }

// La modalidad «Plan de objetivos» nace APAGADA: sin la variable, ni el selector ni las rutas existen y Objetivos Simple no cambia.
export const plansUiEnabled = (): boolean => process.env.NEXT_PUBLIC_OBJECTIVE_PLANS_UI === "1";

export const DEFAULT_TIMEZONE = "America/Hermosillo";
export const MAX_DIMENSIONS = 2;

export const cellId = (key: Pick<CellKey, "members" | "indicator">): string => JSON.stringify([key.members, key.indicator]);

export const toMap = (cells: readonly CellValue[]): Map<string, string> => new Map(cells.map((cell) => [cellId(cell.key), cell.value]));

export const can = (capabilities: readonly Capability[], capability: Capability): boolean => capabilities.includes(capability);

// --- numeros exactos -------------------------------------------------------------------------------------------------------------
// Los valores viajan como texto decimal (29 enteros, 9 decimales). Se suman como enteros escalados: nunca como coma flotante.

const SCALE = 9;
const DECIMAL_TEXT = /^(-?)(\d{1,29})(?:\.(\d{1,9}))?$/;
const ZERO = BigInt(0);
const ONE = BigInt("1000000000");

export function parseDecimal(text: string): bigint | null {
  const match = DECIMAL_TEXT.exec(text.trim());

  if (!match) {
    return null;
  }

  const scaled = BigInt(match[2] + (match[3] ?? "").padEnd(SCALE, "0"));

  return match[1] ? -scaled : scaled;
}

export function formatDecimal(scaled: bigint): string {
  const sign = scaled < ZERO ? "-" : "";
  const digits = (scaled < ZERO ? -scaled : scaled).toString().padStart(SCALE + 1, "0");
  const fraction = digits.slice(-SCALE).replace(/0+$/, "");

  return `${sign}${digits.slice(0, -SCALE)}${fraction ? `.${fraction}` : ""}`;
}

// Motivo por el que un texto no vale para el indicador; null = valido.
export function valueError(indicator: Indicator, text: string): string | null {
  const value = parseDecimal(text);

  if (value === null) {
    return "Escribe un número (hasta 9 decimales).";
  }

  if (indicator.value_type === "entero" && value % ONE !== ZERO) {
    return "Debe ser un número entero.";
  }

  const minimum = indicator.minimum === null ? null : parseDecimal(indicator.minimum);
  const maximum = indicator.maximum === null ? null : parseDecimal(indicator.maximum);

  if (minimum !== null && value < minimum) {
    return `El mínimo es ${indicator.minimum}.`;
  }

  if (maximum !== null && value > maximum) {
    return `El máximo es ${indicator.maximum}.`;
  }

  return null;
}

// --- totales ---------------------------------------------------------------------------------------------------------------------

export interface Total { value: string | null; missing: number; count: number }

// `undefined` o null = sin valor (no es un cero). Un total sin ningun valor es null; con huecos se marca incompleto.
export function total(values: readonly (string | null | undefined)[]): Total {
  let sum = ZERO;
  let present = 0;

  for (const text of values) {
    const value = text === null || text === undefined ? null : parseDecimal(text);

    if (value !== null) {
      sum += value;
      present += 1;
    }
  }

  return { value: present ? formatDecimal(sum) : null, missing: values.length - present, count: values.length };
}

// --- cuadre ----------------------------------------------------------------------------------------------------------------------

export interface ReconciliationStatus { state: "pendiente" | "cuadrado" | "diferencia"; difference: string | null; own: string | null; against: string | null }

// Igual que el modelo: si un lado no tiene ningun valor no hay comparacion ni motivo que pedir.
export function reconcile(rule: Reconciliation, own: readonly string[], against: readonly string[]): ReconciliationStatus {
  const left = total(own).value;
  const right = total(against).value;

  if (left === null || right === null) {
    return { state: "pendiente", difference: null, own: left, against: right };
  }

  const difference = (parseDecimal(left) as bigint) - (parseDecimal(right) as bigint);
  const tolerance = parseDecimal(rule.tolerance) ?? ZERO;
  const absolute = difference < ZERO ? -difference : difference;

  return { state: absolute > tolerance ? "diferencia" : "cuadrado", difference: formatDecimal(difference), own: left, against: right };
}

// --- celdas ----------------------------------------------------------------------------------------------------------------------

export type CellState = "invalida" | "conflicto" | "modificada" | "sin_cambios";

export interface CellView {
  // Lo que se muestra en la casilla: la edicion local, si no el borrador, si no lo publicado.
  text: string;
  state: CellState;
  error: string | null;
}

// `edit` undefined = sin edicion local; "" = retirar del borrador (vuelve a lo publicado, no a cero).
export function cellView(indicator: Indicator, published: string | undefined, draft: string | undefined, edit: string | undefined, conflict: boolean): CellView {
  const text = edit ?? draft ?? published ?? "";
  const error = edit !== undefined && edit.trim() !== "" ? valueError(indicator, edit) : null;

  if (error) {
    return { text, state: "invalida", error };
  }

  if (conflict) {
    return { text, state: "conflicto", error: null };
  }

  const effective = edit === "" ? published : text;
  const changed = effective !== undefined && effective !== "" && (published === undefined || parseDecimal(effective) !== parseDecimal(published));

  return { text, state: changed ? "modificada" : "sin_cambios", error: null };
}

// Tras un 409: celdas que yo edite y que otra sesion tambien cambio desde la version que habia leido.
export function conflicts(edits: ReadonlyMap<string, string>, base: ReadonlyMap<string, string>, latest: ReadonlyMap<string, string>): Map<string, string | null> {
  const found = new Map<string, string | null>();

  for (const id of edits.keys()) {
    if (base.get(id) !== latest.get(id)) {
      found.set(id, latest.get(id) ?? null);
    }
  }

  return found;
}

// --- acciones permitidas -----------------------------------------------------------------------------------------------------------

export interface ActionContext {
  capabilities: readonly Capability[];
  userId: string;
  closed: boolean;
  block: BlockState;
  unsaved: boolean;
  conflicted: boolean;
  invalid: boolean;
  blockingIssues: boolean;
  publicationEnabled: boolean;
}

// Para cada accion: `visible` (la persona tiene el permiso) y `reason` (por que esta deshabilitada; null = disponible). Sin permiso la accion no se dibuja (decision V1).
export interface Action { visible: boolean; reason: string | null }

export const MSG_PUBLICATION_BLOCKED = "La publicación y la anulación siguen bloqueadas hasta validar la concurrencia real.";

export function canCapture(capabilities: readonly Capability[], closed: boolean): boolean {
  return can(capabilities, "capturar") && (!closed || can(capabilities, "corregir_cerrado"));
}

const firstReason = (...reasons: [boolean, string][]): string | null => reasons.find(([applies]) => applies)?.[1] ?? null;

export function blockActions(context: ActionContext): { save: Action; approve: Action; publish: Action } {
  const { capabilities, userId, closed, block } = context;

  return {
    save: {
      visible: canCapture(capabilities, closed),
      reason: firstReason([context.invalid, "Corrige las celdas inválidas."], [!context.unsaved, "No hay cambios sin guardar."]),
    },
    approve: {
      visible: can(capabilities, "aprobar"),
      reason: firstReason(
        [context.conflicted, "Revisa el conflicto antes de aprobar."],
        [context.unsaved, "Hay cambios sin guardar."],
        [block.values.length === 0, "No hay un borrador con cambios."],
        [block.capturers.includes(userId), "Quien captura no puede aprobar el mismo lote."],
        [Boolean(block.approved_by), "Esta versión ya está aprobada."],
        [context.blockingIssues, "Hay puntos pendientes."],
      ),
    },
    publish: {
      visible: can(capabilities, "publicar") && (!closed || can(capabilities, "corregir_cerrado")),
      reason: firstReason(
        [!context.publicationEnabled, MSG_PUBLICATION_BLOCKED],
        [context.conflicted, "Revisa el conflicto antes de publicar."],
        [context.unsaved, "Hay cambios sin guardar."],
        [!block.approved_by, "Falta la aprobación de otra persona sobre esta versión."],
        [context.blockingIssues, "Hay puntos pendientes."],
      ),
    },
  };
}

export function voidActions(capabilities: readonly Capability[], closed: boolean, publicationEnabled: boolean): { approve: Action; void: Action } {
  return {
    approve: { visible: closed && can(capabilities, "aprobar"), reason: null },
    void: {
      visible: can(capabilities, "anular") && (!closed || can(capabilities, "corregir_cerrado")),
      reason: publicationEnabled ? null : MSG_PUBLICATION_BLOCKED,
    },
  };
}

// --- periodos ----------------------------------------------------------------------------------------------------------------------

export type Periodicity = "mensual" | "trimestral" | "personalizada";

const iso = (year: number, month: number, day: number) => new Date(Date.UTC(year, month, day)).toISOString().slice(0, 10);

// El contrato guarda una lista de periodos: la periodicidad solo ayuda a generarla. `from` = "AAAA-MM".
export function generatePeriods(periodicity: Exclude<Periodicity, "personalizada">, from: string, count: number, calendarVersion: string): Period[] {
  const match = /^(\d{4})-(0[1-9]|1[0-2])$/.exec(from);

  if (!match || !Number.isInteger(count) || count < 1 || count > 60) {
    return [];
  }

  const year = Number(match[1]);
  const step = periodicity === "mensual" ? 1 : 3;
  const first = periodicity === "mensual" ? Number(match[2]) - 1 : Math.floor((Number(match[2]) - 1) / 3) * 3;

  return Array.from({ length: count }, (_, index) => {
    const month = first + index * step;
    const start = iso(year, month, 1);
    const key = periodicity === "mensual" ? start.slice(0, 7) : `${start.slice(0, 4)}-T${Math.floor(Number(start.slice(5, 7)) / 3) + 1}`;

    return { key, start, end: iso(year, month + step, 0), calendar_version: calendarVersion };
  });
}

// --- configuracion -----------------------------------------------------------------------------------------------------------------

const duplicated = (keys: string[]) => new Set(keys).size !== keys.length;

// Mismas reglas que `validate_configuration`; devuelve TODOS los problemas para mostrarlos juntos.
export function configurationProblems(name: string, dataset: string, configuration: Configuration): string[] {
  const { dimensions, indicators, blocks, periods, reconciliations } = configuration;
  const problems: string[] = [];
  const add = (applies: boolean, text: string) => {
    if (applies) problems.push(text);
  };

  add(!name.trim(), "Indica el nombre del plan.");
  add(!dataset, "Elige un destino autorizado.");
  add(dimensions.length < 1 || dimensions.length > MAX_DIMENSIONS, "El plan lleva una o dos dimensiones.");
  add(dimensions.some((item) => !item.key.trim() || !item.label.trim() || !item.catalog_id || !item.label_field_id), "Completa nombre, catálogo y campo de presentación de cada dimensión.");
  add(duplicated(dimensions.map((item) => item.key)), "Hay dimensiones con la misma clave.");
  add(indicators.length === 0 || indicators.some((item) => !item.key.trim() || !item.label.trim()), "Completa al menos un indicador.");
  add(duplicated(indicators.map((item) => item.key)), "Hay indicadores con la misma clave.");

  for (const item of indicators) {
    const minimum = item.minimum === null ? null : parseDecimal(item.minimum);
    const maximum = item.maximum === null ? null : parseDecimal(item.maximum);

    add((item.minimum !== null && minimum === null) || (item.maximum !== null && maximum === null), `El rango de «${item.label}» no es numérico.`);
    add(minimum !== null && maximum !== null && minimum > maximum, `El mínimo de «${item.label}» supera su máximo.`);
  }

  const known = new Set(indicators.map((item) => item.key));

  add(blocks.length === 0 || blocks.some((item) => !item.key.trim() || !item.label.trim()), "Completa al menos un bloque.");
  add(duplicated(blocks.map((item) => item.key)), "Hay bloques con la misma clave.");
  add(blocks.some((item) => item.indicators.length === 0 || item.indicators.some((key) => !known.has(key))), "Cada bloque necesita indicadores definidos.");

  try {
    new Intl.DateTimeFormat("es-MX", { timeZone: configuration.calendar_timezone });
  } catch {
    problems.push("La zona horaria del calendario no es válida.");
  }

  add(!configuration.calendar_version.trim(), "Indica la versión del calendario.");
  add(periods.length === 0, "Define al menos un periodo.");
  add(duplicated(periods.map((item) => item.key)) || periods.some((item) => !item.key || !item.start || !item.end || item.start > item.end), "Los periodos no pueden repetirse ni terminar antes de empezar.");

  const ordered = [...periods].sort((a, b) => a.start.localeCompare(b.start));

  add(ordered.some((item, index) => index > 0 && item.start <= ordered[index - 1].end), "Los periodos de un plan no pueden compartir fechas.");

  const inBlock = (block: string, indicator: string) => blocks.find((item) => item.key === block)?.indicators.includes(indicator) === true;

  add(
    reconciliations.some((rule) => rule.block === rule.against_block || !inBlock(rule.block, rule.indicator) || !inBlock(rule.against_block, rule.indicator)),
    "Cada cuadre usa un indicador común a dos bloques distintos.",
  );
  add(reconciliations.some((rule) => (parseDecimal(rule.tolerance) ?? BigInt(-1)) < ZERO), "La tolerancia debe ser cero o mayor.");
  add((parseDecimal(configuration.variation_warning) ?? BigInt(-1)) < ZERO, "El aviso de variación debe ser cero o mayor.");

  return problems;
}

// El contrato guarda la variacion como proporcion (0.5 = 50 %); la pantalla la pide en porcentaje.
export function toPercent(proportion: string): string {
  const value = parseDecimal(proportion);

  return value === null ? proportion : formatDecimal(value * BigInt(100));
}

export function fromPercent(percent: string): string {
  const value = parseDecimal(percent);

  return value === null ? percent : formatDecimal(value / BigInt(100));
}

export function emptyConfiguration(): Configuration {
  return {
    version: 1,
    dimensions: [{ key: "dim1", label: "", catalog_id: "", label_field_id: "" }],
    indicators: [{ key: "ind1", label: "", value_type: "entero", minimum: "0", maximum: null }],
    blocks: [{ key: "bloque1", label: "", indicators: ["ind1"] }],
    calendar_version: "1",
    calendar_timezone: DEFAULT_TIMEZONE,
    approvers: [],
    reconciliations: [],
    variation_warning: "0.5",
    periods: [],
  };
}

// Clave nueva que no choque con las existentes: las claves son estables (las celdas publicadas las usan).
/** Bloques e indicadores: la clave queda en lo publicado, asi que una quitada nunca se vuelve a generar. */
export const freshKey = (prefix: string): string => `${prefix}_${crypto.randomUUID().replaceAll("-", "").slice(0, 12)}`;

export function nextKey(prefix: string, keys: readonly string[]): string {
  let index = keys.length + 1;

  while (keys.includes(`${prefix}${index}`)) index += 1;

  return `${prefix}${index}`;
}
