// Constructor de campos (pantalla "Nuevo campo"): borradores, seleccion, validacion previa y guardado secuencial. Modulo puro (sin React) para probarlo con `npm test`.
//
// Conserva el comportamiento de siempre: un POST por campo, en el orden de la lista, deteniendose en el primer error; los campos ya creados no se reenvian. El BACKEND es la
// autoridad: la validacion de aqui solo da feedback inmediato (formato, reservados y duplicados) y evita viajes con datos obviamente incompletos; un 400/409 del servidor se
// muestra junto al control que lo causa. El valor de `orden` sigue siendo el de siempre (el siguiente libre al agregar la fila): el reordenamiento visual llega despues.
import { buildFormula, emptyDraft, resultTypeOf, validateDraft, type CalculableField, type FormulaDraft } from "@/lib/calculatedFields";
import {
  MSG_NAME_DUPLICATE_DRAFT,
  MSG_NAME_DUPLICATE_EXISTING,
  MSG_NAME_REQUIRED,
  canonicalName,
  mapServerError,
  nameProblem,
  type ServerErrorField,
} from "@/lib/fieldNames";
import { fieldTypeShort } from "@/lib/fieldTypes";

export { MSG_NAME_REQUIRED };

export type FieldKind = "normal" | "calculated";
export type RowStatus = "idle" | "saving" | "done" | "error";

export interface FieldRow {
  id: number;
  kind: FieldKind;
  draft: FormulaDraft;
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  obligatorio: boolean;
  orden: number;
  status: RowStatus;
  // Error del servidor o de la formula. Con `errorField` se muestra junto a ese control; sin el, como error del campo.
  error?: string;
  errorField?: ServerErrorField;
}

export const MSG_LABEL_REQUIRED = "Escribe la etiqueta visible.";
export const MSG_FIX_FIELDS = "Revisa los campos marcados antes de crearlos.";
export const MSG_CREATE_FAILED = "No se pudo crear el campo";
export const MSG_UNEXPECTED = "Ocurrió un error inesperado";

export function emptyRow(id: number, orden: number): FieldRow {
  return {
    id,
    kind: "normal",
    draft: emptyDraft(),
    nombre_campo: "",
    etiqueta: "",
    tipo: "STRING",
    obligatorio: false,
    orden,
    status: "idle",
  };
}

// --- lista y seleccion ---------------------------------------------------------------------------------------------------

export interface BuilderState {
  rows: FieldRow[];
  selectedId: number;
}

// El nuevo campo recibe el siguiente orden libre (el mayor entre las filas y los campos del catalogo, mas uno), como siempre, y queda seleccionado.
export function addRow(state: BuilderState, nextOrden: number, id: number): BuilderState {
  const maxOrden = state.rows.reduce((max, row) => Math.max(max, row.orden), nextOrden - 1);

  return { rows: [...state.rows, emptyRow(id, maxOrden + 1)], selectedId: id };
}

// Un borrador se puede quitar si hay mas de uno y todavia no se creo en el servidor. Nunca se elimina un campo existente desde aqui.
export function canRemoveRow(rows: readonly FieldRow[], id: number): boolean {
  const row = rows.find((item) => item.id === id);

  return rows.length > 1 && row !== undefined && row.status !== "done";
}

// Tras quitar un borrador: si era el seleccionado queda el que ocupaba su lugar (el siguiente) o, si era el ultimo, el anterior; si era otro, la seleccion no cambia.
export function removeRow(state: BuilderState, id: number): BuilderState {
  if (!canRemoveRow(state.rows, id)) {
    return state;
  }

  const index = state.rows.findIndex((row) => row.id === id);
  const rows = state.rows.filter((row) => row.id !== id);

  if (state.selectedId !== id) {
    return { rows, selectedId: state.selectedId };
  }

  return { rows, selectedId: rows[Math.min(index, rows.length - 1)].id };
}

export function updateRow(rows: readonly FieldRow[], id: number, changes: Partial<FieldRow>): FieldRow[] {
  return rows.map((row) => (row.id === id ? { ...row, ...changes } : row));
}

// Un error del servidor asociado al nombre o al tipo se retira en cuanto se edita ESE control (el siguiente envio lo vuelve a comprobar). Un error general se conserva hasta reenviar.
export function applyChanges(row: FieldRow, changes: Partial<FieldRow>): Partial<FieldRow> {
  const clears =
    row.status === "error" && ((row.errorField === "nombre" && "nombre_campo" in changes) || (row.errorField === "tipo" && "tipo" in changes));

  return clears ? { ...changes, status: "idle", error: undefined, errorField: undefined } : changes;
}

// Cambiar a calculado fuerza obligatorio = false (un calculado no se captura). El borrador de la formula se conserva al volver a normal.
export function withKind(row: FieldRow, kind: FieldKind): FieldRow {
  return kind === "calculated" ? { ...row, kind, obligatorio: false } : { ...row, kind };
}

export const KIND_LABEL: Record<FieldKind, string> = { normal: "Normal", calculated: "Calculado" };

export interface RowSummary {
  title: string;
  typeShort: string;
  kindLabel: string;
}

export function rowSummary(row: FieldRow, fields: readonly CalculableField[]): RowSummary {
  const title = row.etiqueta.trim() || row.nombre_campo.trim() || "Campo sin nombre";
  const type = row.kind === "calculated" ? resultTypeOf(row.draft, fields) : row.tipo;

  return { title, typeShort: type ? fieldTypeShort(type) : "Tipo por definir", kindLabel: KIND_LABEL[row.kind] };
}

// --- validacion previa ---------------------------------------------------------------------------------------------------

export interface RowProblems {
  nombre?: string;
  etiqueta?: string;
  formula?: string;
}

export type ProblemControl = "nombre" | "etiqueta" | "formula";

// Problemas propios del campo, sin mirar a los demas: formato, reservado, etiqueta y formula.
export function rowProblems(row: FieldRow, fields: readonly CalculableField[]): RowProblems {
  const problems: RowProblems = {};
  const name = nameProblem(row.nombre_campo);

  if (name) {
    problems.nombre = name;
  }

  if (row.etiqueta.trim() === "") {
    problems.etiqueta = MSG_LABEL_REQUIRED;
  }

  if (row.kind === "calculated") {
    const formula = validateDraft(row.draft, fields);

    if (formula.length > 0) {
      problems.formula = formula[0];
    }
  }

  return problems;
}

// Duplicados, sin distinguir mayusculas (como el backend): contra los demas campos de la lista (incluidos los ya creados en esta sesion) y contra los campos activos del
// catalogo. Un nombre invalido o reservado no se compara: ya tiene su propio mensaje.
function duplicateProblem(row: FieldRow, rows: readonly FieldRow[], fields: readonly CalculableField[]): string | null {
  const name = canonicalName(row.nombre_campo);

  if (rows.some((other) => other.id !== row.id && canonicalName(other.nombre_campo) === name)) {
    return MSG_NAME_DUPLICATE_DRAFT;
  }

  return fields.some((field) => field.activo !== false && canonicalName(field.nombre_campo) === name) ? MSG_NAME_DUPLICATE_EXISTING : null;
}

// Problemas de todos los campos PENDIENTES (los ya creados no se vuelven a validar). Solo aparecen en el mapa los que tienen algun problema.
export function validateRows(rows: readonly FieldRow[], fields: readonly CalculableField[]): Map<number, RowProblems> {
  const result = new Map<number, RowProblems>();

  for (const row of rows) {
    if (row.status === "done") {
      continue;
    }

    const problems = rowProblems(row, fields);

    if (!problems.nombre) {
      const duplicate = duplicateProblem(row, rows, fields);

      if (duplicate) {
        problems.nombre = duplicate;
      }
    }

    if (hasProblems(problems)) {
      result.set(row.id, problems);
    }
  }

  return result;
}

export const hasProblems = (problems: RowProblems): boolean => Object.keys(problems).length > 0;

// Primer control con problema de un campo (para llevar el foco): el nombre, luego la etiqueta; la formula no recibe foco automatico.
export function firstProblemControl(problems: RowProblems): ProblemControl | null {
  return problems.nombre ? "nombre" : problems.etiqueta ? "etiqueta" : problems.formula ? "formula" : null;
}

// Revisa las filas pendientes. Devuelve la primera con problemas, para seleccionarla y mostrar sus errores.
export function firstInvalidRow(
  rows: readonly FieldRow[],
  fields: readonly CalculableField[],
): { row: FieldRow; problems: RowProblems; control: ProblemControl } | null {
  const validation = validateRows(rows, fields);

  for (const row of rows) {
    const problems = validation.get(row.id);

    if (problems) {
      return { row, problems, control: firstProblemControl(problems) as ProblemControl };
    }
  }

  return null;
}

// --- payload -------------------------------------------------------------------------------------------------------------

// Normal: el mismo cuerpo de siempre. Calculado: sin tipo (lo decide la formula) y nunca obligatorio.
export function buildPayload(row: FieldRow): Record<string, unknown> {
  const base = { nombre_campo: row.nombre_campo.trim().toUpperCase(), etiqueta: row.etiqueta };

  if (row.kind === "calculated") {
    return { ...base, obligatorio: false, orden: row.orden, calculo: buildFormula(row.draft) };
  }

  return { ...base, tipo: row.tipo, obligatorio: row.obligatorio, orden: row.orden };
}

// --- guardado secuencial -------------------------------------------------------------------------------------------------

export interface PostResult {
  ok: boolean;
  status?: number;
  json: () => Promise<{ detail?: unknown }>;
}

export type SaveOutcome = { outcome: "nothing-to-save" } | { outcome: "completed" } | { outcome: "stopped"; failedId: number };

// El `detail` del backend suele ser texto; en algunos rechazos de permisos es un objeto con `message`. Nunca se muestra "[object Object]".
function detailText(detail: unknown): string {
  if (typeof detail === "string" && detail.trim() !== "") {
    return detail;
  }

  if (detail && typeof detail === "object" && typeof (detail as { message?: unknown }).message === "string") {
    return (detail as { message: string }).message;
  }

  return MSG_CREATE_FAILED;
}

// Guarda las filas pendientes UNA POR UNA, en el orden de la lista (las compuestas por formula necesitan los campos ya creados). Se detiene en el primer error y deja ese campo
// en estado de error (asociado a su control cuando el backend lo permite); los campos ya creados quedan "done" y no se reenvian al reintentar. `post` y `onStatus` los pone quien
// llama (la solicitud real y el estado de la pantalla).
export async function saveRows(
  rows: readonly FieldRow[],
  fields: readonly CalculableField[],
  post: (payload: Record<string, unknown>) => Promise<PostResult>,
  onStatus: (id: number, changes: Partial<FieldRow>) => void,
): Promise<SaveOutcome> {
  const pending = rows.filter((row) => row.status !== "done");

  if (pending.length === 0) {
    return { outcome: "nothing-to-save" };
  }

  for (const row of pending) {
    onStatus(row.id, { status: "saving", error: undefined, errorField: undefined });

    try {
      if (row.kind === "calculated") {
        // Validacion de UX (el backend vuelve a validar todo): evita un viaje con una formula incompleta.
        const problems = validateDraft(row.draft, fields);

        if (problems.length > 0) {
          onStatus(row.id, { status: "error", error: problems[0] });
          return { outcome: "stopped", failedId: row.id };
        }
      }

      const response = await post(buildPayload(row));

      if (!response.ok) {
        const errorData = await response.json();

        onStatus(row.id, { status: "error", ...mapServerError(response.status, detailText(errorData.detail)) });
        return { outcome: "stopped", failedId: row.id };
      }

      onStatus(row.id, { status: "done" });
    } catch (err) {
      onStatus(row.id, { status: "error", error: err instanceof Error ? err.message : MSG_UNEXPECTED });
      return { outcome: "stopped", failedId: row.id };
    }
  }

  return { outcome: "completed" };
}
