// CAT-LOOKUP etapa 4: referencias entre catalogos. Modulo puro (sin React) para probarlo con `npm test`.
//
// El BACKEND es la autoridad (contrato, permisos, llaves, vigencia): aqui solo hay presentacion y validacion de UX. Con la funcion apagada el esquema NO trae `capabilities.reference_keys`, ningun
// campo trae `es_referencia` y esta interfaz no muestra nada. Los rechazos llegan como `detail = { code, message, ... }`; se muestra el mensaje del servidor, nunca «[object Object]».

import type { CatalogField } from "@/services/catalogSchema";

export interface ReferenceContract {
  v: number;
  catalogo_id: string;
  campo_llave_id: string;
  campo_presentacion_id: string;
}

export type ReferenceState = "OK" | "VACIA" | "NO_ENCONTRADA" | "CONFLICTO" | "INACTIVA";

export interface ReferenceCell {
  presentacion: string | null;
  estado: ReferenceState | string | null;
}

export interface ReferenceOption {
  llave: string | number;
  presentacion: string | null;
}

export interface ReferenceOptionsPage {
  data: ReferenceOption[];
  siguiente: string | null;
}

export interface IncomingReference {
  catalogo_id: string;
  nombre: string;
  campo_id: string;
  nombre_campo: string;
  activo: boolean;
}

// CAT-LOOKUP etapa 5: datos publicados de otros modulos (p. ej. lotes de objetivos) que dependen de este catalogo; el servidor solo informa nombre de consumidor y conteo.
export interface ReferenceConsumer {
  nombre: string;
  total: number;
}

export function consumersNote(consumers: ReferenceConsumer[] | null | undefined): string | null {
  const used = (consumers ?? []).filter((item) => Number.isInteger(item.total) && item.total > 0);

  if (used.length === 0) {
    return null;
  }

  const total = used.reduce((sum, item) => sum + item.total, 0);

  return `${total === 1 ? "1 dato publicado" : `${total} datos publicados`} de ${used.map((item) => item.nombre).join(", ")} ${total === 1 ? "depende" : "dependen"} de esta llave.`;
}

// Estados textuales (ADR-LK-001 §24): el estado se comunica con texto, el color solo lo refuerza.
export const REFERENCE_STATE_LABEL: Record<string, string> = {
  OK: "Válida",
  VACIA: "Vacía",
  NO_ENCONTRADA: "No encontrada",
  CONFLICTO: "Llave repetida en origen",
  INACTIVA: "Inactiva",
};

export type ReferenceTone = "success" | "neutral" | "warning" | "danger";

export const REFERENCE_STATE_TONE: Record<string, ReferenceTone> = {
  OK: "success",
  VACIA: "neutral",
  NO_ENCONTRADA: "danger",
  CONFLICTO: "warning",
  INACTIVA: "warning",
};

export const MSG_REFERENCE_FALLBACK = "No se pudo completar la operación de referencias.";
export const MSG_NO_KEY_IN_ORIGIN = "Este catálogo todavía no tiene una llave de referencia declarada. Decláralo en su pantalla de campos antes de referenciarlo.";
export const MSG_OPTIONS_FAILED = "No se pudieron cargar las opciones.";

// ¿La interfaz de referencias esta habilitada? Solo si el backend lo anuncia en el esquema.
export function referencesEnabled(schema: { capabilities?: { reference_keys?: boolean } | null } | null | undefined): boolean {
  return schema?.capabilities?.reference_keys === true;
}

export function isReferenceField(field: Pick<CatalogField, "es_referencia"> | null | undefined): boolean {
  return field?.es_referencia === true;
}

// Estado de la celda de un campo REFERENCIA dentro de una fila (`_referencias` lo arma el backend). Sin dato: null.
export function referenceCellOf(row: Record<string, unknown> | null | undefined, fieldName: string): ReferenceCell | null {
  const all = row?.["_referencias"];

  if (typeof all !== "object" || all === null) {
    return null;
  }

  const cell = (all as Record<string, unknown>)[fieldName];

  if (typeof cell !== "object" || cell === null) {
    return null;
  }

  const { presentacion, estado } = cell as Record<string, unknown>;

  return { presentacion: typeof presentacion === "string" ? presentacion : null, estado: typeof estado === "string" ? estado : null };
}

export function stateLabel(state: string | null | undefined): string {
  return (state && REFERENCE_STATE_LABEL[state]) || "Sin estado";
}

export function stateTone(state: string | null | undefined): ReferenceTone {
  return (state && REFERENCE_STATE_TONE[state]) || "neutral";
}

// Texto de una opcion: el NOMBRE antes que la llave (decision del Owner, §30). Sin nombre se muestra la llave sola.
export function optionLabel(option: ReferenceOption): string {
  const key = String(option.llave);
  const name = (option.presentacion ?? "").trim();

  return name === "" ? key : `${name} · ${key}`;
}

// Valor que viaja en el formulario: la LLAVE (texto; el backend la normaliza y valida).
export function optionValue(option: ReferenceOption): string {
  return String(option.llave);
}

export function optionsUrl(apiUrl: string, catalogId: string, campoId: string, params: { q?: string; cursor?: string | null; limit?: number } = {}): string {
  const query = new URLSearchParams();
  const text = (params.q ?? "").trim();

  if (text) {
    query.set("q", text);
  }

  if (params.cursor) {
    query.set("cursor", params.cursor);
  }

  if (params.limit) {
    query.set("limit", String(params.limit));
  }

  const suffix = query.toString();

  return `${apiUrl}/catalogs/${encodeURIComponent(catalogId)}/fields/${encodeURIComponent(campoId)}/reference-options${suffix ? `?${suffix}` : ""}`;
}

// Mensaje a mostrar de un cuerpo de error del backend.
export function referenceFailureMessage(body: unknown, fallback: string = MSG_REFERENCE_FALLBACK): string {
  const detail = typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : undefined;

  if (typeof detail === "string" && detail.trim() !== "") {
    return detail;
  }

  if (typeof detail === "object" && detail !== null && !Array.isArray(detail)) {
    const message = (detail as { message?: unknown }).message;

    if (typeof message === "string" && message.trim() !== "") {
      return message;
    }
  }

  return fallback;
}

export function referenceFailureCode(body: unknown): string | null {
  const detail = typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : undefined;
  const code = typeof detail === "object" && detail !== null ? (detail as { code?: unknown }).code : undefined;

  return typeof code === "string" ? code : null;
}

// Llave declarada (True) o reservada (False) de un catalogo; solo la ven ADMIN y SUPER_ADMIN.
export function declaredKey(fields: CatalogField[]): CatalogField | null {
  return fields.find((field) => field.clave_referencia === true) ?? null;
}

export function reservedKey(fields: CatalogField[]): CatalogField | null {
  return fields.find((field) => field.clave_referencia === false) ?? null;
}

// Campos que pueden ser llave: texto o entero, activos, normales (el backend decide; esto solo ordena la lista).
export function keyCandidates(fields: CatalogField[]): CatalogField[] {
  return fields.filter((field) => field.activo && field.calculado !== true && field.es_referencia !== true && ["STRING", "INT64"].includes(field.tipo.toUpperCase()));
}

// Campos que pueden ser presentacion: ni calculados ni imagen ni la llave.
export function presentationCandidates(fields: CatalogField[]): CatalogField[] {
  const key = declaredKey(fields);

  return fields.filter((field) => field.activo && field.calculado !== true && field.tipo.toUpperCase() !== "IMAGEN" && field.campo_id !== key?.campo_id);
}

// Accion de llave de cada fila de la lista de campos: "declared" (retirar), "reserved" o "candidate" (declarar), null (sin accion). Con una llave declarada o reservada solo ESE campo tiene
// accion: el servidor no permite sustituirla. Un catalogo de objetivos no declara llave; en uno historico solo su clave de negocio.
export type KeyAction = "declared" | "reserved" | "candidate" | null;

export function keyActionOf(field: CatalogField, fields: CatalogField[], options: { normalCatalog: boolean; historicCatalog: boolean }): KeyAction {
  if (!options.normalCatalog) {
    return null;
  }

  const holder = declaredKey(fields) ?? reservedKey(fields);

  if (holder) {
    if (holder.campo_id !== field.campo_id) {
      return null;
    }

    return holder.clave_referencia === true ? "declared" : "reserved";
  }

  const eligible = keyCandidates([field]).length === 1 && (!options.historicCatalog || field.clave_negocio === true);

  return eligible ? "candidate" : null;
}

// Opcion del selector de tipo en «Nuevo campo». No es un tipo fisico: el servidor toma el de la llave del origen.
export const REFERENCE_TYPE = "REFERENCIA";

export interface ReferenceFieldDraft {
  nombre_campo: string;
  etiqueta: string;
  localId: string;
  origenId: string;
  llaveId: string;
  valorId: string;
}

export type ReferenceDraftProblems = Partial<Record<"nombre_campo" | "etiqueta" | "localId" | "origenId" | "llaveId" | "valorId", string>>;

const NAME_PATTERN = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

// Los mismos tipos que admite el servidor: con que se puede comparar y que se puede traer.
const MATCH_TYPES = ["STRING", "INT64", "NUMERIC", "DATE"];
const VALUE_TYPES = ["STRING", "INT64", "NUMERIC", "DATE", "DATETIME", "TIMESTAMP", "BOOL"];

const usable = (fields: CatalogField[], types: string[]) =>
  fields.filter((field) => field.activo !== false && field.calculado !== true && field.es_referencia !== true && types.includes(field.tipo.toUpperCase()));

export const matchCandidates = (fields: CatalogField[]) => usable(fields, MATCH_TYPES);
export const valueCandidates = (fields: CatalogField[]) => usable(fields, VALUE_TYPES);

export function validateReferenceDraft(draft: ReferenceFieldDraft): ReferenceDraftProblems {
  const problems: ReferenceDraftProblems = {};

  if (!NAME_PATTERN.test(draft.nombre_campo.trim())) {
    problems.nombre_campo = "Usa letras, números y guion bajo; debe empezar con una letra.";
  }

  if (draft.etiqueta.trim() === "") {
    problems.etiqueta = "Escribe la etiqueta del campo.";
  }

  if (draft.localId === "") {
    problems.localId = "Elige el campo de esta tabla que identifica el registro.";
  }

  if (draft.origenId === "") {
    problems.origenId = "Elige el catálogo de origen.";
  }

  if (draft.llaveId === "") {
    problems.llaveId = "Elige el campo con el que se compara.";
  }

  if (draft.valorId === "") {
    problems.valorId = "Elige el campo que quieres traer.";
  }

  return problems;
}

// Cuerpo de `POST /catalogs/{id}/fields` para un campo que trae datos de otro catalogo (un campo calculado de cruce). El tipo lo fija el servidor.
export function buildReferencePayload(draft: ReferenceFieldDraft, originFields: CatalogField[], order: number): Record<string, unknown> | null {
  const value = valueCandidates(originFields).find((field) => field.campo_id === draft.valorId);

  if (!value) {
    return null;
  }

  return {
    nombre_campo: draft.nombre_campo.trim(),
    etiqueta: draft.etiqueta.trim(),
    obligatorio: false,
    orden: order,
    calculo: {
      v: 1,
      op: "LOOKUP",
      args: [{ field: draft.localId }],
      origen: { catalogo_id: draft.origenId, llave_id: draft.llaveId, valor_id: draft.valorId },
      tipo: value.tipo.toUpperCase(),
    },
  };
}

// Resumen de una referencia para la lista de campos: «Referencia a Clientes · muestra Nombre» (el contrato solo llega a ADMIN y SUPER_ADMIN).
export function referenceSummary(contract: ReferenceContract | null | undefined, catalogName: (id: string) => string | null, fieldName: (id: string) => string | null): string | null {
  if (!contract) {
    return null;
  }

  const origin = catalogName(contract.catalogo_id);
  const shown = fieldName(contract.campo_presentacion_id);

  return `Referencia a ${origin ?? "otro catálogo"}${shown ? ` · muestra ${shown}` : ""}`;
}

// Texto de dependencias entrantes para el aviso de eliminacion: se nombran SOLO los catalogos a los que el usuario tiene acceso; el resto solo se cuenta.
export function incomingSummary(items: IncomingReference[], canSee: (catalogId: string) => boolean): { named: string[]; hidden: number } {
  const named: string[] = [];
  let hidden = 0;

  for (const item of items) {
    if (canSee(item.catalogo_id)) {
      named.push(`${item.nombre} (${item.nombre_campo})`);
    } else {
      hidden += 1;
    }
  }

  return { named, hidden };
}
