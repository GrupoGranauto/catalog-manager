// Constructor de campos (pantalla "Nuevo campo"): borradores, seleccion, orden, validacion previa y guardado por LOTE. Modulo puro (sin React) para probarlo con `npm test`.
//
// Paso E: el guardado es UNA solicitud `POST /catalogs/{id}/fields/batch` con todos los borradores (antes: un POST por campo). El lote es atomico: o se crean todos o ninguno. El BACKEND
// es la autoridad: la validacion de aqui solo da feedback inmediato (formato, reservados y duplicados) y evita viajes con datos obviamente incompletos; los errores estables del servidor
// (codigo + client_id + campo) se muestran junto al control que los causa. El orden de creacion es el de la lista: no se envia `orden` y el servidor asigna el siguiente libre a cada
// campo EN EL ORDEN DEL LOTE, asi que reordenar la lista cambia el orden de los campos creados.
import { buildFormula, emptyDraft, resultTypeOf, validateDraft, type CalculableField, type FormulaDraft } from "@/lib/calculatedFields";
import {
  MSG_NAME_DUPLICATE_DRAFT,
  MSG_NAME_DUPLICATE_EXISTING,
  MSG_NAME_REQUIRED,
  canonicalName,
  nameProblem,
  type ServerErrorField,
} from "@/lib/fieldNames";
import { dropOn, moveById, type MoveDirection } from "@/lib/fieldOrder";
import { fieldTypeShort, isImageType } from "@/lib/fieldTypes";
import { parseStructureFailure, type StructureFailure, type StructureIssue } from "@/lib/structureErrors";

export { MSG_NAME_REQUIRED };

export type FieldKind = "normal" | "calculated";
export type RowStatus = "idle" | "saving" | "done" | "error";
// Control al que se asocia un error del servidor.
export type RowErrorField = ServerErrorField | "etiqueta" | "formula";

export interface FieldRow {
  id: number;
  kind: FieldKind;
  draft: FormulaDraft;
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  obligatorio: boolean;
  orden: number;
  // Solo de un campo REFERENCIA: catalogo de origen y campo que se muestra.
  localId?: string;
  origenId?: string;
  llaveId?: string;
  presentacionId?: string;
  status: RowStatus;
  // Error del servidor o de la formula. Con `errorField` se muestra junto a ese control; sin el, como error del campo.
  error?: string;
  errorField?: RowErrorField;
  // TODOS los errores del servidor de este campo, por control ("general" = no asociable). `error`/`errorField` conservan el primero.
  issues?: Partial<Record<RowErrorField | "general", string>>;
  // campo_id definitivo, asignado por el servidor al crearlo.
  campoId?: string;
}

export const MSG_LABEL_REQUIRED = "Escribe la etiqueta visible.";
export const MSG_FIX_FIELDS = "Revisa los campos marcados antes de crearlos.";
export const MSG_CREATE_FAILED = "No se pudo crear los campos";
export const MSG_UNEXPECTED = "Ocurrió un error inesperado";

export function emptyRow(id: number, orden = 1): FieldRow {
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

// ORDEN AUTOMATICO: el orden de un borrador es su POSICION en la lista (1..n) y se recalcula tras cada cambio (agregar, quitar, mover). Nadie escribe numeros: no hay huecos, duplicados ni
// orden 0. Es la posicion en que se CREARAN (el lote no envia `orden`: el servidor asigna el siguiente libre a cada campo en el orden de la lista, al final del catalogo).
export function normalizeRowOrder(rows: readonly FieldRow[]): FieldRow[] {
  return rows.map((row, index) => (row.orden === index + 1 ? row : { ...row, orden: index + 1 }));
}

// El nuevo campo va al final de la lista (su orden es la ultima posicion) y queda seleccionado.
export function addRow(state: BuilderState, id: number): BuilderState {
  const rows = normalizeRowOrder([...state.rows, emptyRow(id)]);

  return { rows, selectedId: id };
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
  const rows = normalizeRowOrder(state.rows.filter((row) => row.id !== id));

  if (state.selectedId !== id) {
    return { rows, selectedId: state.selectedId };
  }

  return { rows, selectedId: rows[Math.min(index, rows.length - 1)].id };
}

export function updateRow(rows: readonly FieldRow[], id: number, changes: Partial<FieldRow>): FieldRow[] {
  return rows.map((row) => (row.id === id ? { ...row, ...changes } : row));
}

// Control que edita cada cambio parcial de la fila.
const CONTROL_OF_CHANGE: Partial<Record<keyof FieldRow, RowErrorField>> = { nombre_campo: "nombre", etiqueta: "etiqueta", tipo: "tipo", draft: "formula" };

// Un error del servidor asociado a un control se retira en cuanto se edita ESE control (el siguiente envio lo vuelve a comprobar). Un error general se conserva hasta reenviar.
export function applyChanges(row: FieldRow, requested: Partial<FieldRow>): Partial<FieldRow> {
  // Cambiar a imagen apaga «Obligatorio» (todavia no se admite en imagenes).
  const changes = requested.tipo !== undefined && isImageType(requested.tipo) ? { ...requested, obligatorio: false } : requested;

  if (row.status !== "error") {
    return changes;
  }

  const issues = { ...(row.issues ?? (row.errorField && row.error ? { [row.errorField]: row.error } : {})) };
  let touched = false;

  for (const key of Object.keys(changes) as (keyof FieldRow)[]) {
    const control = CONTROL_OF_CHANGE[key];

    if (control && control in issues) {
      delete issues[control];
      touched = true;
    }
  }

  if (!touched) {
    return changes;
  }

  const remaining = Object.entries(issues) as [RowErrorField | "general", string][];

  if (remaining.length === 0) {
    return { ...changes, status: "idle", error: undefined, errorField: undefined, issues: undefined };
  }

  const [first, message] = remaining[0];

  return { ...changes, issues, error: message, errorField: first === "general" ? undefined : first };
}

// Cambiar a calculado fuerza obligatorio = false (un calculado no se captura). El borrador de la formula se conserva al volver a normal.
export function withKind(row: FieldRow, kind: FieldKind): FieldRow {
  return kind === "calculated" ? { ...row, kind, obligatorio: false } : { ...row, kind };
}

// Reordenar los borradores (el orden de la lista es el orden de creacion). Solo estado local: ninguna solicitud.
const rowsInOrder = (rows: readonly FieldRow[], ids: readonly number[]): FieldRow[] => ids.map((id) => rows.find((row) => row.id === id) as FieldRow);

export function moveRow(rows: readonly FieldRow[], id: number, direction: MoveDirection): FieldRow[] {
  return normalizeRowOrder(rowsInOrder(rows, moveById(rows.map((row) => row.id), id, direction)));
}

export function dropRow(rows: readonly FieldRow[], fromId: number, toId: number): FieldRow[] {
  return normalizeRowOrder(rowsInOrder(rows, dropOn(rows.map((row) => row.id), fromId, toId)));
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

  return { title, typeShort: type === "REFERENCIA" ? "Referencia" : type ? fieldTypeShort(type) : "Tipo por definir", kindLabel: KIND_LABEL[row.kind] };
}

// --- validacion previa ---------------------------------------------------------------------------------------------------

export interface RowProblems {
  nombre?: string;
  etiqueta?: string;
  formula?: string;
}

export type ProblemControl = "nombre" | "etiqueta" | "formula";

// Problemas propios del campo, sin mirar a los demas: formato, reservado, etiqueta y formula.
export function rowProblems(row: FieldRow, fields: readonly CalculableField[], rows: readonly FieldRow[] = []): RowProblems {
  const problems: RowProblems = {};
  const name = nameProblem(row.nombre_campo);

  if (name) {
    problems.nombre = name;
  }

  if (row.etiqueta.trim() === "") {
    problems.etiqueta = MSG_LABEL_REQUIRED;
  }

  if (row.kind === "calculated") {
    const formula = validateDraft(row.draft, referenceFields(rows, fields, row.id));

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

    const problems = rowProblems(row, fields, rows);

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

// --- referencias entre campos del mismo lote ---------------------------------------------------------------------------------

// Un campo calculado puede usar los campos normales YA creados y los campos normales de ESTE lote. En el editor los del lote aparecen como campos con un campo_id con este prefijo; al
// enviar, cada referencia se convierte al formato tipado del backend: `{kind: "client", id}` (campo del lote) o `{kind: "field", id}` (campo existente). Nunca cadenas sueltas.
export const CLIENT_REF_PREFIX = "client:";

// Identificador de un borrador en el lote. Estable durante toda la edicion (sale del id interno de la fila) y valido para el backend (letras, numeros, guion y guion bajo, 1 a 64).
export const clientIdOf = (row: { id: number }): string => `c${row.id}`;

// Los campos NORMALES del lote, vistos como campos para el editor de formulas. Un borrador ya creado usa su campo_id real. Se excluye la fila indicada (un campo no se usa a si mismo).
export function draftFieldsOf(rows: readonly FieldRow[], exceptId?: number): CalculableField[] {
  return rows
    .filter((row) => row.kind === "normal" && row.id !== exceptId && (row.status !== "done" || row.campoId))
    .map((row) => ({
      campo_id: row.status === "done" && row.campoId ? row.campoId : `${CLIENT_REF_PREFIX}${clientIdOf(row)}`,
      nombre_campo: row.nombre_campo.trim().toUpperCase() || "(sin nombre)",
      etiqueta: row.etiqueta,
      tipo: row.tipo,
      activo: true,
      calculado: false,
    }));
}

// Campos que una formula puede usar: los del catalogo mas los normales del lote.
export function referenceFields(rows: readonly FieldRow[], fields: readonly CalculableField[], exceptId?: number): CalculableField[] {
  const existing = new Set(fields.map((field) => field.campo_id));

  return [...fields, ...draftFieldsOf(rows, exceptId).filter((field) => !existing.has(field.campo_id))];
}

export type BatchReference = { kind: "client" | "field"; id: string };

export function batchReference(campoId: string): BatchReference {
  return campoId.startsWith(CLIENT_REF_PREFIX) ? { kind: "client", id: campoId.slice(CLIENT_REF_PREFIX.length) } : { kind: "field", id: campoId };
}

// La formula del contrato con las referencias tipadas del lote.
export function buildBatchFormula(draft: FormulaDraft): Record<string, unknown> {
  const formula = buildFormula(draft);

  return { ...formula, args: formula.args.map((arg) => ("field" in arg ? { ...arg, field: batchReference(arg.field) } : arg)) };
}

// --- payload del lote ----------------------------------------------------------------------------------------------------------

// Normal: tipo y obligatorio. Calculado: sin tipo (lo decide la formula) y nunca obligatorio. Sin `orden`: el servidor lo asigna en el orden del lote.
export function buildBatchField(row: FieldRow): Record<string, unknown> {
  const base = { client_id: clientIdOf(row), nombre_campo: row.nombre_campo.trim().toUpperCase(), etiqueta: row.etiqueta };

  if (row.kind === "calculated") {
    return { ...base, obligatorio: false, calculo: buildBatchFormula(row.draft) };
  }

  return { ...base, tipo: row.tipo, obligatorio: row.obligatorio && !isImageType(row.tipo) };
}

export const pendingRows = (rows: readonly FieldRow[]): FieldRow[] => rows.filter((row) => row.status !== "done");

export function buildBatchPayload(rows: readonly FieldRow[]): { fields: Record<string, unknown>[] } {
  return { fields: pendingRows(rows).map(buildBatchField) };
}

// --- respuesta del lote --------------------------------------------------------------------------------------------------------

export interface PostResult {
  ok: boolean;
  status?: number;
  json: () => Promise<unknown>;
}

export interface BatchView {
  status: "ready" | "pending" | "not_required";
  reason?: string;
}

interface BatchCreated {
  client_id: string;
  campo_id: string;
}

const CONTROL_OF_FIELD: Record<string, RowErrorField> = { nombre_campo: "nombre", tipo: "tipo", etiqueta: "etiqueta", calculo: "formula" };

// Exito: cada borrador queda "creado" con el campo_id que asigno el servidor (client_id -> campo_id).
export function applyBatchSuccess(rows: readonly FieldRow[], body: unknown): { rows: FieldRow[]; view: BatchView } {
  const created = body && typeof body === "object" && Array.isArray((body as { fields?: unknown }).fields) ? ((body as { fields: BatchCreated[] }).fields) : [];
  const byClient = new Map(created.map((item) => [item.client_id, item.campo_id]));
  const rawView = body && typeof body === "object" ? (body as { view?: BatchView }).view : undefined;
  const view: BatchView = rawView && typeof rawView.status === "string" ? rawView : { status: "not_required" };

  return {
    rows: rows.map((row) =>
      row.status === "done" ? row : { ...row, status: "done", error: undefined, errorField: undefined, issues: undefined, campoId: byClient.get(clientIdOf(row)) ?? row.campoId },
    ),
    view,
  };
}

export interface BatchFailureResult {
  rows: FieldRow[];
  // Mensajes de problemas que no pertenecen a ningun borrador (limite del lote, limite de calculados...).
  general: string[];
  // Primer borrador con error (para seleccionarlo) y su primer control.
  firstErrorId: number | null;
  firstErrorControl: RowErrorField | null;
}

// Fallo con errores estables: cada uno va al borrador de su `client_id`, asociado a su control. Los borradores sin error vuelven a "idle" (el lote es atomico: no se creo ninguno).
export function applyBatchFailure(rows: readonly FieldRow[], issues: readonly StructureIssue[]): BatchFailureResult {
  const perRow = new Map<number, Partial<Record<RowErrorField | "general", string>>>();
  const general: string[] = [];

  for (const issue of issues) {
    const target = rows.find((row) => row.status !== "done" && issue.client_id === clientIdOf(row));

    if (!target) {
      general.push(issue.message);
      continue;
    }

    const control = (issue.field && CONTROL_OF_FIELD[issue.field]) || "general";
    const current = perRow.get(target.id) ?? {};

    if (!(control in current)) {
      current[control] = issue.message;
    }

    perRow.set(target.id, current);
  }

  let firstErrorId: number | null = null;
  let firstErrorControl: RowErrorField | null = null;

  const next = rows.map((row): FieldRow => {
    const found = perRow.get(row.id);

    if (row.status === "done") {
      return row;
    }

    if (!found) {
      return { ...row, status: "idle", error: undefined, errorField: undefined, issues: undefined };
    }

    const [control, message] = Object.entries(found)[0] as [RowErrorField | "general", string];

    if (firstErrorId === null) {
      firstErrorId = row.id;
      firstErrorControl = control === "general" ? null : control;
    }

    return { ...row, status: "error", error: message, errorField: control === "general" ? undefined : control, issues: found };
  });

  return { rows: next, general, firstErrorId, firstErrorControl };
}

// Libera los borradores tras un fallo que no es de un campo concreto (conflicto, red, permisos): se conservan tal cual y se pueden reenviar.
export function resetRows(rows: readonly FieldRow[]): FieldRow[] {
  return rows.map((row) => (row.status === "done" ? row : { ...row, status: "idle", error: undefined, errorField: undefined, issues: undefined }));
}

export type BatchOutcome =
  | { outcome: "nothing-to-save" }
  | { outcome: "invalid"; rows: FieldRow[]; firstInvalidId: number }
  | { outcome: "created"; rows: FieldRow[]; view: BatchView }
  | { outcome: "failed"; failure: StructureFailure; rows: FieldRow[]; general: string[]; firstErrorId: number | null; firstErrorControl: RowErrorField | null };

// Envia TODOS los borradores pendientes en UNA solicitud (`post` la pone quien llama). No hay reintentos ni vuelta a POST individuales: un error normal del lote se informa tal cual.
// Una formula o un nombre obviamente incompletos nunca llegan al servidor (el backend vuelve a validar todo).
export async function submitBatch(
  rows: readonly FieldRow[],
  fields: readonly CalculableField[],
  post: (payload: { fields: Record<string, unknown>[] }) => Promise<PostResult>,
): Promise<BatchOutcome> {
  if (pendingRows(rows).length === 0) {
    return { outcome: "nothing-to-save" };
  }

  const invalid = firstInvalidRow(rows, fields);

  if (invalid) {
    return { outcome: "invalid", rows: [...rows], firstInvalidId: invalid.row.id };
  }

  let response: PostResult;

  try {
    response = await post(buildBatchPayload(rows));
  } catch (err) {
    const failure: StructureFailure = { kind: "global", message: err instanceof Error && err.message ? err.message : MSG_UNEXPECTED };

    return { outcome: "failed", failure, rows: resetRows(rows), general: [], firstErrorId: null, firstErrorControl: null };
  }

  let body: unknown = null;

  try {
    body = await response.json();
  } catch {
    body = null;
  }

  if (response.ok) {
    return { outcome: "created", ...applyBatchSuccess(rows, body) };
  }

  const failure = parseStructureFailure(response.status, body);

  if (failure.kind === "issues") {
    const applied = applyBatchFailure(rows, failure.issues);

    return { outcome: "failed", failure, ...applied };
  }

  return { outcome: "failed", failure, rows: resetRows(rows), general: [], firstErrorId: null, firstErrorControl: null };
}

// Aviso tras crear los campos cuando la vista de campos calculados quedo PENDIENTE (la metadata ya esta confirmada). `ready` y `not_required` no necesitan aviso.
export function viewNotice(view: BatchView): { tone: "warning" | "info"; text: string } | null {
  if (view.status !== "pending") {
    return null;
  }

  if (view.reason === "sync_failed") {
    return {
      tone: "warning",
      text: "La vista de los campos calculados no se pudo actualizar, así que todavía no están disponibles. Usa «Actualizar tabla» en la pantalla de campos para repararla.",
    };
  }

  return { tone: "info", text: "La vista de los campos calculados se generará cuando se cree o actualice la tabla del catálogo." };
}
