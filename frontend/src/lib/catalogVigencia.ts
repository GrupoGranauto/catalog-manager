// Historial por vigencia (H-D). Modulo puro (sin React) para probarlo con `npm test`.
//
// Espejo de backend/app/services/catalog_vigencia.py / temporal_versions.py: el backend es la autoridad (valida modo, configuracion, fechas, versiones esperadas); aqui solo se decide que
// mostrar y se arman los cuerpos de las peticiones. El modo SIEMPRE sale de `modo_vigencia` de la metadata del catalogo (nunca del nombre, de las columnas ni de `_vigencia_*`).
//
// Semantica de fechas: el backend guarda `_vigencia_hasta` EXCLUSIVA (primer dia en que ya NO esta en vigor). La interfaz habla en lenguaje de negocio: «fecha de baja» = ultimo dia en
// vigor = hasta - 1 dia. Las fechas son DATE (AAAA-MM-DD) y se tratan como texto/UTC: nunca se pasan por la zona horaria del navegador.

export const VIGENCIA_MODES = ["actual", "historico"] as const;

export type VigenciaMode = (typeof VIGENCIA_MODES)[number];

export const DEFAULT_VIGENCIA_MODE: VigenciaMode = "actual";

export const VIGENCIA_MODE_LABELS: Record<VigenciaMode, string> = {
  actual: "Actual",
  historico: "Histórico",
};

export const VIGENCIA_MODE_HELP: Record<VigenciaMode, string> = {
  actual: "Un registro por fila; los cambios sobrescriben el valor anterior.",
  historico: "Conserva el historial: cada cambio relevante crea una nueva vigencia con su fecha efectiva y nada se elimina.",
};

export const MSG_HISTORIC_NO_OBJECTIVES = "Un catálogo de objetivos no puede tener historial por vigencia.";
export const MSG_HISTORIC_NO_IMAGES = "Un catálogo con historial por vigencia no admite imágenes.";
export const MSG_HISTORIC_NO_FILE = "Crear un catálogo desde un archivo siempre genera un catálogo con vigencia actual. Para un histórico, créalo vacío y usa la importación inicial.";
export const MSG_VIGENCIA_IMMUTABLE = "El modo de vigencia se elige al crear el catálogo y no se puede cambiar.";
export const MSG_CONFIG_IMMUTABLE = "La clave de negocio y los campos que generan nueva vigencia se definen antes de crear la tabla física y después no se pueden cambiar.";

export const HISTORIC_IMPORT_MAX_ROWS = 5000;
export const MSG_HISTORIC_IMPORT_LIMIT = `Máximo ${HISTORIC_IMPORT_MAX_ROWS.toLocaleString("en-US")} filas por importación histórica`;
export const MSG_HISTORIC_IMPORT_ONLY_NEW = "Solo se crearán entidades nuevas: no se actualizan las existentes ni se reconstruye historial.";

// Rango de la fecha efectiva de una importacion inicial (igual que el backend: catalog_vigencia.EFFECTIVE_DATE_MIN/MAX).
export const EFFECTIVE_DATE_MIN = "1990-01-01";
export const EFFECTIVE_DATE_MAX = "2100-12-31";

// Columnas tecnicas: no son campos configurables ni editables.
export const TECHNICAL_COLUMNS = ["_entidad_id", "_version", "_vigencia_desde", "_vigencia_hasta"] as const;

export function isTechnicalColumn(name: string | null | undefined): boolean {
  return typeof name === "string" && (TECHNICAL_COLUMNS as readonly string[]).includes(name.toLowerCase());
}

// --- modo ------------------------------------------------------------------------------------------------------------------------------------------------------

// Modo EFECTIVO de una fila de metadata: sin valor, NULL o desconocido (metadata anterior) = actual.
export function vigenciaModeOf(catalog: { modo_vigencia?: string | null } | null | undefined): VigenciaMode {
  const value = typeof catalog?.modo_vigencia === "string" ? catalog.modo_vigencia.trim().toLowerCase() : "";

  return (VIGENCIA_MODES as readonly string[]).includes(value) ? (value as VigenciaMode) : DEFAULT_VIGENCIA_MODE;
}

export function isHistoricCatalog(catalog: { modo_vigencia?: string | null } | null | undefined): boolean {
  return vigenciaModeOf(catalog) === "historico";
}

// Reglas de la CREACION (dimension independiente del tipo Normal | Objetivos). Devuelven el motivo por el que una opcion no esta disponible, o null si lo esta.
export function historicUnavailableReason(input: { type: string; hasFile: boolean }): string | null {
  if (input.type === "objetivos") {
    return MSG_HISTORIC_NO_OBJECTIVES;
  }

  if (input.hasFile) {
    return MSG_HISTORIC_NO_FILE;
  }

  return null;
}

// Con modo historico no se pueden elegir objetivos ni imagenes.
export function objectivesUnavailableReason(mode: VigenciaMode): string | null {
  return mode === "historico" ? MSG_HISTORIC_NO_OBJECTIVES : null;
}

export function imagesUnavailableReason(mode: VigenciaMode): string | null {
  return mode === "historico" ? MSG_HISTORIC_NO_IMAGES : null;
}

// Modo efectivo en la creacion: con un archivo, o con tipo objetivos, nunca es historico (la interfaz lo impide antes del envio).
export function effectiveVigenciaMode(selected: VigenciaMode, input: { type: string; hasFile: boolean }): VigenciaMode {
  return selected === "historico" && historicUnavailableReason(input) !== null ? "actual" : selected;
}

// El modo viaja solo cuando es historico: un catalogo actual se crea exactamente como antes.
export function vigenciaPayload(mode: VigenciaMode): Record<string, unknown> {
  return mode === "historico" ? { modo_vigencia: "historico" } : {};
}

// --- configuracion (clave de negocio / campos versionados) ------------------------------------------------------------------------------------------------------------

export interface ConfigurableField {
  nombre_campo: string;
  tipo: string;
  calculado?: boolean;
  clave_negocio?: boolean | null;
  versionado?: boolean | null;
}

// Campos que pueden formar parte de la configuracion: ni calculados, ni imagenes, ni columnas tecnicas.
export function configurableFields<T extends ConfigurableField>(fields: T[]): T[] {
  return fields.filter((field) => field.calculado !== true && field.tipo.toUpperCase() !== "IMAGEN" && !isTechnicalColumn(field.nombre_campo));
}

export interface VigenciaConfig {
  clave_negocio: string[];
  versionado: string[];
}

export function savedConfig(fields: ConfigurableField[]): VigenciaConfig {
  return {
    clave_negocio: fields.filter((field) => field.clave_negocio === true).map((field) => field.nombre_campo),
    versionado: fields.filter((field) => field.versionado === true).map((field) => field.nombre_campo),
  };
}

export const hasSavedKey = (fields: ConfigurableField[]): boolean => savedConfig(fields).clave_negocio.length > 0;

export const MSG_CONFIG_NEEDS_KEY = "Elige al menos un campo como clave de negocio (identifica a cada registro).";
export const MSG_CONFIG_OVERLAP = "Un campo no puede ser clave de negocio y generar nueva vigencia a la vez.";
export const MSG_CONFIG_UNKNOWN = "Hay campos de la configuración que no existen o no se pueden usar.";

// Validacion previa al envio (el backend vuelve a validar). `keys` puede ser compuesta; `versioned` puede estar vacia (cero campos que generen nueva vigencia es valido: toda edicion es una correccion).
export function validateConfig(config: VigenciaConfig, fields: ConfigurableField[]): string | null {
  const allowed = new Set(configurableFields(fields).map((field) => field.nombre_campo));

  if (config.clave_negocio.length === 0) {
    return MSG_CONFIG_NEEDS_KEY;
  }

  if (config.clave_negocio.some((name) => !allowed.has(name)) || config.versionado.some((name) => !allowed.has(name))) {
    return MSG_CONFIG_UNKNOWN;
  }

  if (config.clave_negocio.some((name) => config.versionado.includes(name))) {
    return MSG_CONFIG_OVERLAP;
  }

  return null;
}

export function sameConfig(a: VigenciaConfig, b: VigenciaConfig): boolean {
  const norm = (values: string[]) => [...values].sort().join("\u0000");

  return norm(a.clave_negocio) === norm(b.clave_negocio) && norm(a.versionado) === norm(b.versionado);
}

// Orden estable de los nombres segun el orden de los campos.
export function inFieldOrder(names: string[], fields: ConfigurableField[]): string[] {
  const order = fields.map((field) => field.nombre_campo);

  return [...names].sort((a, b) => order.indexOf(a) - order.indexOf(b));
}

// Una tabla historica necesita la configuracion guardada antes de crearse.
export function createTableBlockedReason(isHistoric: boolean, tableExists: boolean, fields: ConfigurableField[]): string | null {
  if (!isHistoric || tableExists) {
    return null;
  }

  return hasSavedKey(fields) ? null : "Antes de crear la tabla define la clave de negocio del catálogo histórico.";
}

// --- fechas (DATE) -----------------------------------------------------------------------------------------------------------------------------------------------

const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

export function isIsoDate(value: unknown): value is string {
  if (typeof value !== "string" || !DATE_RE.test(value)) {
    return false;
  }

  const [, y, m, d] = DATE_RE.exec(value)!;
  const date = new Date(Date.UTC(Number(y), Number(m) - 1, Number(d)));

  return date.getUTCFullYear() === Number(y) && date.getUTCMonth() === Number(m) - 1 && date.getUTCDate() === Number(d);
}

export function addDays(value: string, days: number): string {
  const [, y, m, d] = DATE_RE.exec(value)!;
  const date = new Date(Date.UTC(Number(y), Number(m) - 1, Number(d) + days));

  return date.toISOString().slice(0, 10);
}

// Hoy en America/Hermosillo (UTC-7 fijo, sin horario de verano), igual que el backend.
export function todayHermosillo(now: Date = new Date()): string {
  return new Date(now.getTime() - 7 * 3600 * 1000).toISOString().slice(0, 10);
}

// Ultimo dia en vigor (fecha de baja de negocio) a partir de `_vigencia_hasta` EXCLUSIVA.
export function bajaFromHasta(hasta: string | null | undefined): string | null {
  return isIsoDate(hasta) ? addDays(hasta, -1) : null;
}

const MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];

// «14 mar 2026». Sin zona horaria: es un DATE de negocio.
export function formatBusinessDate(value: string | null | undefined): string {
  if (!isIsoDate(value)) {
    return "—";
  }

  const [, y, m, d] = DATE_RE.exec(value)!;

  return `${Number(d)} ${MONTHS[Number(m) - 1]} ${y}`;
}

// --- versiones ------------------------------------------------------------------------------------------------------------------------------------------------------

export interface HistoryVersion {
  registro_id?: string | null;
  version: number;
  vigencia_desde: string;
  vigencia_hasta: string | null;
  fecha_baja?: string | null;
  vigente: boolean;
  futura: boolean;
  valores: Record<string, unknown>;
}

export interface EntityHistory {
  entidad_id: string;
  versiones: HistoryVersion[];
  consistente: boolean;
  // false: sin permiso de historial el backend solo entrega la situacion actual.
  completo?: boolean;
}

export type VersionStatus = "vigente" | "programada" | "cerrada";

export const VERSION_STATUS_LABELS: Record<VersionStatus, string> = {
  vigente: "Vigente",
  programada: "Programada",
  cerrada: "Cerrada",
};

// Estado de una version a partir de lo que calcula el backend (`vigente`, `futura`); una version que ya no esta en vigor y no es futura esta cerrada.
export function versionStatus(version: Pick<HistoryVersion, "vigente" | "futura">): VersionStatus {
  if (version.futura) {
    return "programada";
  }

  return version.vigente ? "vigente" : "cerrada";
}

export const VERSION_STATUS_TONES: Record<VersionStatus, "success" | "info" | "neutral"> = {
  vigente: "success",
  programada: "info",
  cerrada: "neutral",
};

// Mas reciente primero (por numero de version real, nunca por posicion).
export function sortedVersions(versions: HistoryVersion[]): HistoryVersion[] {
  return [...versions].sort((a, b) => b.version - a.version);
}

// Texto de vigencia en lenguaje de negocio. «Fecha de baja» solo cuando la version esta cerrada (tiene `hasta`).
export function vigenciaText(version: Pick<HistoryVersion, "vigencia_desde" | "vigencia_hasta" | "fecha_baja">): { desde: string; baja: string | null } {
  const baja = version.fecha_baja ?? bajaFromHasta(version.vigencia_hasta);

  return { desde: formatBusinessDate(version.vigencia_desde), baja: baja ? formatBusinessDate(baja) : null };
}

export interface EntityState {
  // Version mas reciente: su numero es el `expected_version` REAL de cualquier operacion sobre la entidad.
  last: HistoryVersion | null;
  // La ultima version sigue abierta (sin `hasta`): se puede cambiar o dar de baja. Si esta cerrada: reingreso.
  open: boolean;
  expectedVersion: number | null;
}

export function entityState(versions: HistoryVersion[]): EntityState {
  const last = sortedVersions(versions)[0] ?? null;

  return { last, open: last !== null && last.vigencia_hasta === null, expectedVersion: last ? last.version : null };
}

export const canChangeEntity = (state: EntityState): boolean => state.open;
export const canCloseEntity = (state: EntityState): boolean => state.open;
export const canReactivateEntity = (state: EntityState): boolean => state.last !== null && !state.open;

// --- fecha efectiva de una operacion ---------------------------------------------------------------------------------------------------------------------------------

export type EffectiveKind = "futura" | "hoy" | "pasada" | "invalida";

export function effectiveKind(value: string, today: string): EffectiveKind {
  if (!isIsoDate(value)) {
    return "invalida";
  }

  return value > today ? "futura" : value === today ? "hoy" : "pasada";
}

export const MSG_RETROACTIVE_WARNING = "Este cambio modificará la vigencia histórica desde la fecha indicada.";
export const MSG_FUTURE_NOTE = "El cambio quedará programado: la vista actual seguirá mostrando la vigencia de hoy hasta esa fecha.";
export const MSG_EFFECTIVE_REQUIRED = "Indica la fecha efectiva (AAAA-MM-DD).";

// Error local de una fecha obligatoria (el backend vuelve a validar).
export function effectiveDateError(value: string): string | null {
  return isIsoDate(value) ? null : MSG_EFFECTIVE_REQUIRED;
}

export function importDateError(value: string): string | null {
  if (!isIsoDate(value)) {
    return MSG_EFFECTIVE_REQUIRED;
  }

  return value < EFFECTIVE_DATE_MIN || value > EFFECTIVE_DATE_MAX ? `La fecha efectiva debe estar entre ${EFFECTIVE_DATE_MIN} y ${EFFECTIVE_DATE_MAX}.` : null;
}

// --- cuerpos de peticion --------------------------------------------------------------------------------------------------------------------------------------

export function buildCreateEntityPayload(values: Record<string, unknown>, effectiveDate: string): Record<string, unknown> {
  return { ...values, fecha_efectiva: effectiveDate };
}

// `expectedVersion` es la version REAL recibida del backend (nunca un conteo visual).
export function buildChangePayload(input: { values: Record<string, unknown>; effectiveDate: string; expectedVersion: number }): Record<string, unknown> {
  return { fecha_efectiva: input.effectiveDate, expected_version: input.expectedVersion, values: input.values };
}

export function buildClosePayload(input: { closeDate: string; expectedVersion: number }): Record<string, unknown> {
  return { fecha_baja: input.closeDate, expected_version: input.expectedVersion };
}

export function buildReactivatePayload(input: { startDate: string; expectedVersion: number; values?: Record<string, unknown> }): Record<string, unknown> {
  return { fecha_inicio: input.startDate, expected_version: input.expectedVersion, ...(input.values && Object.keys(input.values).length > 0 ? { values: input.values } : {}) };
}

// Solo lo que CAMBIO respecto de los valores actuales (para el resumen y para no enviar campos sin cambios).
export function changedValues(current: Record<string, unknown>, next: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};

  for (const [name, value] of Object.entries(next)) {
    // Vacio y null son lo mismo (un campo sin valor).
    const before = current[name] === "" ? null : (current[name] ?? null);
    const after = value === "" ? null : (value ?? null);

    if (String(before) !== String(after)) {
      out[name] = value;
    }
  }

  return out;
}

// --- exportacion -----------------------------------------------------------------------------------------------------------------------------------------------------

export type ExportScope = "actual" | "bajas" | "historico";

export const EXPORT_SCOPE_LABELS: Record<ExportScope, string> = { actual: "Estado actual", bajas: "Bajas actuales", historico: "Historial completo" };
export const EXPORT_SCOPE_HELP: Record<ExportScope, string> = {
  actual: "Una fila por registro vigente hoy.",
  bajas: "Una fila por registro dado de baja, con su periodo (_vigencia_desde, _vigencia_hasta).",
  historico: "Incluye las versiones anteriores, la vigente y las programadas a futuro, con las columnas de vigencia (_entidad_id, _version, _vigencia_desde, _vigencia_hasta). _vigencia_hasta es el primer día en que la versión ya no está vigente (vacío = sigue vigente).",
};
export const DEFAULT_EXPORT_SCOPE: ExportScope = "actual";

// Parametro `vigencia` solo en catalogos historicos; un catalogo actual exporta exactamente como antes.
export function exportVigenciaParam(isHistoric: boolean, scope: ExportScope): string | null {
  return isHistoric ? scope : null;
}

// --- registros dados de baja (catalogo Normal con «conservar bajas») -------------------------------------------------------------------------------------------------

export const RECORD_STATES = ["activos", "inactivos", "todos"] as const;

export type RecordState = (typeof RECORD_STATES)[number];

export const RECORD_STATE_LABELS: Record<RecordState, string> = { activos: "Activos", inactivos: "Inactivos", todos: "Todos" };

export const MSG_RETENTION_HELP = "Al dar de baja un registro se conserva y puede reactivarse; no se elimina. No se puede cambiar después.";

// `estado` viaja solo con conservacion de bajas y cuando no es el valor por omision (el default del backend ya es `activos`).
export function recordStateParam(retains: boolean, state: RecordState): string | null {
  return retains && state !== "activos" ? state : null;
}

// NULL (filas anteriores a la columna) cuenta como activo, igual que en el backend.
export const isInactiveRecord = (record: Record<string, unknown>): boolean => record["_activo"] === false;

// --- lista de registros ------------------------------------------------------------------------------------------------------------------------------------------------

export type ListScope = "actual" | "bajas" | "todos";

export const LIST_SCOPE_LABELS: Record<ListScope, string> = { actual: "Estado actual", bajas: "Bajas", todos: "Todas las versiones" };

// Quien puede ver el historial elige entre el estado actual y todas las versiones; los demas, entre el estado actual y las bajas vigentes.
export function listScopeOptions(canViewHistory: boolean): readonly ListScope[] {
  return canViewHistory ? ["actual", "todos"] : ["actual", "bajas"];
}

// Alcance de exportacion que corresponde a lo que se ve: las bajas se exportan como bajas; el historial completo solo si se elige a proposito.
export function exportScopeFor(listScope: ListScope, chosen: ExportScope): ExportScope {
  if (chosen === "historico") {
    return chosen;
  }

  return listScope === "bajas" ? "bajas" : "actual";
}

// `vigencia` solo en historicos y solo cuando no es el valor por omision (el default del backend ya es `actual`).
export function listVigenciaParam(isHistoric: boolean, scope: ListScope): string | null {
  return isHistoric && scope !== "actual" ? scope : null;
}

export interface EntityRow {
  entidadId: string | null;
  version: number | null;
  registroId: string;
}

// Identidad de una fila de la lista de un catalogo historico (la entidad y la version salen de las columnas tecnicas de la fila).
export function entityRowOf(record: Record<string, unknown>): EntityRow {
  const entity = record["_entidad_id"];
  const version = record["_version"];

  return {
    entidadId: typeof entity === "string" && entity ? entity : null,
    version: typeof version === "number" ? version : typeof version === "string" && /^\d+$/.test(version) ? Number(version) : null,
    registroId: String(record["registro_id"] ?? ""),
  };
}

// Estado de una FILA de la lista (columnas tecnicas `_vigencia_desde` / `_vigencia_hasta`) frente a hoy en Hermosillo. `_vigencia_hasta` es exclusiva: la version sigue en vigor mientras hoy < hasta.
export function rowStatus(record: Record<string, unknown>, today: string): VersionStatus | null {
  const desde = record["_vigencia_desde"];
  const hasta = record["_vigencia_hasta"];
  const from = typeof desde === "string" ? desde.slice(0, 10) : null;
  const to = typeof hasta === "string" ? hasta.slice(0, 10) : null;

  if (!from || !isIsoDate(from)) {
    return null;
  }

  if (from > today) {
    return "programada";
  }

  return to === null || to > today ? "vigente" : "cerrada";
}

// Texto «desde … · baja …» de una fila.
export function rowVigenciaText(record: Record<string, unknown>): { desde: string; baja: string | null } {
  const desde = typeof record["_vigencia_desde"] === "string" ? (record["_vigencia_desde"] as string).slice(0, 10) : null;
  const hasta = typeof record["_vigencia_hasta"] === "string" ? (record["_vigencia_hasta"] as string).slice(0, 10) : null;
  const baja = bajaFromHasta(hasta);

  return { desde: formatBusinessDate(desde), baja: baja ? formatBusinessDate(baja) : null };
}

// Identificador legible de una entidad (valores de su clave de negocio, p. ej. «A1» o «E1 / S2»).
export function entityLabel(record: Record<string, unknown>, keyFields: string[]): string {
  const parts = keyFields.map((name) => record[name]).filter((value) => value !== null && value !== undefined && value !== "");

  return parts.length > 0 ? parts.map(String).join(" / ") : "registro";
}
