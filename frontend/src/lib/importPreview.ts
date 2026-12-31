// Importador avanzado: estado de las columnas elegidas y del mapeo. Modulo puro (sin React) para probarlo con `npm test`. El backend vuelve a validar todo.

import { canonicalName, nameProblem } from "@/lib/fieldNames";

export interface AnalyzedField {
  indice: number;
  nombre_campo: string;
  etiqueta_original: string;
  tipo: string;
  duplicado: boolean;
  vacios: number;
}

export interface ImportColumn {
  indice: number;
  original: string;
  nombre: string;
  tipo: string;
  incluir: boolean;
  duplicado: boolean;
}

export interface ImportValidation {
  bloqueado: boolean;
  registros_a_insertar: number;
  registros_a_actualizar: number;
  duplicados_omitidos: number;
  filas_omitidas: number;
  duplicados: string[];
  errores: string[];
  // MOT-03: solo llega si las fechas sin zona se leyeron como UTC por ser una exportacion anterior.
  zona_origen?: { zona: string; origen: string };
  // Solo al actualizar un historico con el archivo.
  sincronizacion?: SyncDetail;
}

export type SyncKind = "alta" | "cambio" | "correccion" | "reingreso" | "baja";

export interface SyncDetail {
  cuentas: Record<SyncKind | "sin_cambios", number>;
  filas: { tipo: SyncKind; fila: number | null; registro: string; detalle: string }[];
  total_filas_detalle: number;
}

export const SYNC_LABELS: Record<SyncKind | "sin_cambios", string> = {
  alta: "Altas",
  cambio: "Cambios de vigencia",
  correccion: "Correcciones",
  reingreso: "Reingresos",
  baja: "Bajas",
  sin_cambios: "Sin cambios",
};

// La columna de fecha de baja se propone sola cuando su encabezado la nombra.
export const suggestLeaveColumn = (headers: string[]): number | null => {
  const index = headers.findIndex((header) => /^fecha[ _]*(de[ _]*)?baja$/i.test(header.trim()));
  return index < 0 ? null : index;
};

export type Sample = (string | null)[][];

export type ColumnMapping = Record<string, number | null>;

export const initColumns = (fields: AnalyzedField[]): ImportColumn[] =>
  fields.map((field) => ({
    indice: field.indice,
    original: field.etiqueta_original,
    nombre: field.nombre_campo,
    tipo: field.tipo,
    incluir: true,
    duplicado: field.duplicado,
  }));

export const includedColumns = (columns: ImportColumn[]): ImportColumn[] => columns.filter((column) => column.incluir);

// Lo que se envia: solo las columnas elegidas, en el orden en que quedaron.
export const columnsPayload = (columns: ImportColumn[]) =>
  includedColumns(columns).map((column) => ({ indice: column.indice, nombre_campo: canonicalName(column.nombre), tipo: column.tipo }));

// Problema del nombre de una columna elegida (formato, reservado o repetido entre las elegidas).
export function columnProblem(columns: ImportColumn[], column: ImportColumn): string | null {
  if (!column.incluir) return null;

  const problem = nameProblem(column.nombre);

  if (problem) return problem;

  const name = canonicalName(column.nombre);

  return includedColumns(columns).filter((other) => canonicalName(other.nombre) === name).length > 1 ? "Este nombre se repite en otra columna." : null;
}

export function columnsProblem(columns: ImportColumn[]): string | null {
  if (includedColumns(columns).length === 0) return "Selecciona al menos una columna para importar.";

  return columns.some((column) => columnProblem(columns, column) !== null) ? "Corrige los nombres de columna marcados." : null;
}

// Una fila sin ningun valor en las columnas elegidas no se importa: tampoco se muestra.
const withValues = (rows: Sample): Sample => rows.filter((row) => row.some((value) => value !== null));

// Encabezados y filas de ejemplo tal como quedaran: solo las columnas elegidas, en su orden y con su nombre.
export function columnSample(columns: ImportColumn[], rows: Sample): { headers: string[]; rows: Sample } {
  const chosen = includedColumns(columns);

  return { headers: chosen.map((column) => canonicalName(column.nombre)), rows: withValues(rows.map((row) => chosen.map((column) => row[column.indice] ?? null))) };
}

export function mappingSample(fields: string[], mapping: ColumnMapping, rows: Sample): { headers: string[]; rows: Sample } {
  const chosen = fields.filter((name) => mapping[name] !== null && mapping[name] !== undefined);

  return { headers: chosen, rows: withValues(rows.map((row) => chosen.map((name) => row[mapping[name] as number] ?? null))) };
}

export function mappingProblem(required: string[], mapping: ColumnMapping): string | null {
  const used = Object.values(mapping).filter((value): value is number => value !== null && value !== undefined);

  if (used.length === 0) return "Asigna al menos una columna del archivo a un campo.";

  if (new Set(used).size !== used.length) return "Una columna del archivo está asignada a dos campos.";

  const missing = required.filter((name) => mapping[name] === null || mapping[name] === undefined);

  return missing.length > 0 ? `Asigna una columna a: ${missing.join(", ")}.` : null;
}

// Con nada que escribir y algo que corregir no se ofrece importar.
export const canImport = (validation: ImportValidation): boolean =>
  !validation.bloqueado && (validation.registros_a_insertar + validation.registros_a_actualizar > 0 || (validation.filas_omitidas === 0 && validation.duplicados_omitidos === 0));

// Resumen de la confirmacion: lo que realmente se escribira (nuevos y por actualizar). Los duplicados omitidos y las filas con error no se procesan.
export const confirmationTotals = (validation: ImportValidation): { total: number } => ({
  total: validation.registros_a_insertar + validation.registros_a_actualizar,
});
