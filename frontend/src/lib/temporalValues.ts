// Captura de valores de campos en los formularios del historial (nueva vigencia, reingreso). Modulo puro (sin React) para probarlo con `npm test`.
//
// Reutiliza las reglas de entrada de siempre (fieldLimits: tipos estrictos y limites); el backend vuelve a validar. Un campo vacio es `null`.

import { fieldInputError, parseNumericInput } from "@/lib/fieldLimits";

export interface ValueField {
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  obligatorio?: boolean;
}

// Texto inicial de un control a partir del valor que devuelve el backend.
export function textOf(type: string, value: unknown): string {
  if (type.toUpperCase() === "BOOL") {
    return value === true ? "true" : value === false ? "false" : "";
  }

  return value !== null && value !== undefined ? String(value) : "";
}

export type ParsedValue = { ok: true; value: unknown } | { ok: false; message: string };

export function parseFieldText(field: ValueField, text: string): ParsedValue {
  const type = field.tipo.toUpperCase();
  const label = field.etiqueta || field.nombre_campo;

  if (text.trim() === "") {
    return field.obligatorio ? { ok: false, message: `${label}: es obligatorio.` } : { ok: true, value: null };
  }

  const problem = fieldInputError(label, type, text);

  if (problem) {
    return { ok: false, message: `${label}: ${problem}` };
  }

  if (type === "INT64" || type === "NUMERIC") {
    const parsed = parseNumericInput(type, text);

    return parsed.ok ? { ok: true, value: parsed.value } : { ok: false, message: `${label}: ${parsed.message}` };
  }

  if (type === "BOOL") {
    return { ok: true, value: text === "true" };
  }

  return { ok: true, value: text };
}

// Valores de TODOS los campos dados a partir de sus textos; devuelve el primer problema si lo hay.
export function parseAll(fields: ValueField[], texts: Record<string, string>): { ok: true; values: Record<string, unknown> } | { ok: false; message: string } {
  const values: Record<string, unknown> = {};

  for (const field of fields) {
    const parsed = parseFieldText(field, texts[field.nombre_campo] ?? "");

    if (!parsed.ok) {
      return { ok: false, message: parsed.message };
    }

    values[field.nombre_campo] = parsed.value;
  }

  return { ok: true, values };
}

// Valor legible para el resumen y el historial.
export function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "—";
  }

  if (typeof value === "boolean") {
    return value ? "Sí" : "No";
  }

  return String(value);
}
