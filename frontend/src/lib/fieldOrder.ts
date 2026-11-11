// Reordenamiento de campos: logica pura (sin React) para probarla con `npm test`. La usan la lista del constructor (borradores) y el panel de campos existentes.
//
// El reordenamiento es LOCAL hasta que el usuario guarda: mover no hace ninguna solicitud. Al guardar se envia UNA sola vez `PUT /catalogs/{id}/fields/order` con el conjunto completo:
//   expected = el estado cargado (campo_id + orden) ; fields = el estado editado (campo_id + orden 1..n, permutacion exacta). Sin PUT individuales, sin swaps, sin numeros temporales.

import { MSG_REQUEST_FAILED, parseStructureFailure } from "@/lib/structureErrors";

export type MoveDirection = -1 | 1;

// Mueve el elemento de `from` a `to` (indices). Fuera de rango o sin cambio devuelve la misma lista.
export function moveItem<T>(list: readonly T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= list.length || to >= list.length) {
    return [...list];
  }

  const next = [...list];
  const [item] = next.splice(from, 1);

  next.splice(to, 0, item);

  return next;
}

export function canMove(length: number, index: number, direction: MoveDirection): boolean {
  const target = index + direction;

  return index >= 0 && index < length && target >= 0 && target < length;
}

// Subir/bajar un elemento (botones y teclado).
export function moveById<T>(ids: readonly T[], id: T, direction: MoveDirection): T[] {
  const index = ids.indexOf(id);

  return canMove(ids.length, index, direction) ? moveItem(ids, index, index + direction) : [...ids];
}

// Soltar `fromId` sobre `toId` (arrastre): ocupa la posicion del destino.
export function dropOn<T>(ids: readonly T[], fromId: T, toId: T): T[] {
  const from = ids.indexOf(fromId);
  const to = ids.indexOf(toId);

  return from < 0 || to < 0 ? [...ids] : moveItem(ids, from, to);
}

export function sameSequence<T>(a: readonly T[], b: readonly T[]): boolean {
  return a.length === b.length && a.every((value, index) => value === b[index]);
}

export interface OrderedField {
  campo_id: string;
  orden: number;
}

// ids en el orden en que estan cargados (por `orden`, desempate por campo_id para ser determinista).
export function idsByOrder(fields: readonly OrderedField[]): string[] {
  return [...fields].sort((a, b) => a.orden - b.orden || a.campo_id.localeCompare(b.campo_id)).map((item) => item.campo_id);
}

// Cuerpo de `PUT /fields/order`: `expected` = estado cargado, `fields` = estado editado con la permutacion exacta 1..n.
export function buildReorderBody(loaded: readonly OrderedField[], orderedIds: readonly string[]): { expected: OrderedField[]; fields: OrderedField[] } {
  return {
    expected: idsByOrder(loaded).map((campo_id) => ({ campo_id, orden: loaded.find((item) => item.campo_id === campo_id)?.orden as number })),
    fields: orderedIds.map((campo_id, index) => ({ campo_id, orden: index + 1 })),
  };
}

// Sin cambios respecto de lo cargado = no hay nada que guardar (no se envia ninguna solicitud).
export function hasOrderChanges(loaded: readonly OrderedField[], orderedIds: readonly string[]): boolean {
  return !sameSequence(idsByOrder(loaded), orderedIds);
}

// Tras recargar la estructura: conserva el orden local de los campos que siguen existiendo y agrega al final los nuevos (en su orden cargado).
export function reconcileOrder(local: readonly string[], fresh: readonly string[]): string[] {
  const alive = new Set(fresh);
  const kept = local.filter((id) => alive.has(id));
  const known = new Set(kept);

  return [...kept, ...fresh.filter((id) => !known.has(id))];
}

// Clave estable del estado cargado (para detectar que el servidor entrego otro).
export function loadedKey(fields: readonly OrderedField[]): string {
  return idsByOrder(fields)
    .map((id) => `${id}:${fields.find((item) => item.campo_id === id)?.orden}`)
    .join("|");
}

// --- guardado del orden ------------------------------------------------------------------------------------------------------

export interface ReorderPostResult {
  ok: boolean;
  status?: number;
  json: () => Promise<unknown>;
}

export interface ReorderView {
  status: string;
  reason?: string;
}

export type ReorderOutcome =
  | { outcome: "nothing-to-save" }
  // Exito: `confirmed` (campo_id + orden confirmados por el servidor) pasa a ser el nuevo `expected`.
  | { outcome: "saved"; confirmed: OrderedField[]; view?: ReorderView }
  // `kind: "order"` = la pantalla trabajaba sobre un orden anterior (FIELD_ORDER_CONFLICT, o el conjunto de campos cambio): se descartan los cambios locales y se recarga.
  // `kind: "structure"` = otra operacion de estructura esta modificando o modifico los campos: se recarga pero los cambios locales se conservan. Nunca se reintenta solo.
  | { outcome: "conflict"; kind: "order" | "structure"; message: string }
  | { outcome: "error"; message: string };

// UNA sola solicitud `PUT /fields/order` con el conjunto completo (expected = cargado, fields = editado). Sin cambios no envia nada. `put` lo pone quien llama.
export async function submitReorder(loaded: readonly OrderedField[], orderedIds: readonly string[], put: (body: ReturnType<typeof buildReorderBody>) => Promise<ReorderPostResult>): Promise<ReorderOutcome> {
  if (!hasOrderChanges(loaded, orderedIds)) {
    return { outcome: "nothing-to-save" };
  }

  const body = buildReorderBody(loaded, orderedIds);
  let response: ReorderPostResult;

  try {
    response = await put(body);
  } catch (err) {
    return { outcome: "error", message: err instanceof Error && err.message ? err.message : MSG_REQUEST_FAILED };
  }

  let json: unknown = null;

  try {
    json = await response.json();
  } catch {
    json = null;
  }

  if (response.ok) {
    const fields = json && typeof json === "object" ? (json as { fields?: unknown }).fields : undefined;
    const view = json && typeof json === "object" ? (json as { view?: ReorderView }).view : undefined;

    return { outcome: "saved", confirmed: Array.isArray(fields) ? (fields as OrderedField[]) : body.fields, view: view && typeof view.status === "string" ? view : undefined };
  }

  const failure = parseStructureFailure(response.status, json);

  if (failure.kind === "structure-conflict") {
    return { outcome: "conflict", kind: "structure", message: failure.message };
  }

  if (failure.kind === "order-conflict" || (failure.kind === "issues" && failure.issues.some((issue) => issue.code === "FIELD_NOT_FOUND" || issue.code === "FIELD_CATALOG_MISMATCH"))) {
    return { outcome: "conflict", kind: "order", message: failure.message };
  }

  return { outcome: "error", message: failure.message };
}
