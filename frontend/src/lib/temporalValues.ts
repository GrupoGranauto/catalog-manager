// Captura de valores de campos en los formularios del historial (nueva vigencia, reingreso). Modulo puro (sin React) para probarlo con `npm test`.
//
// Reutiliza las reglas de entrada de siempre (fieldLimits: tipos estrictos y limites); el backend vuelve a validar. Un campo vacio es `null`.

import { changedValues } from "@/lib/catalogVigencia";
import { fieldInputError, parseNumericInput } from "@/lib/fieldLimits";
import { formatInstant } from "@/lib/hermosillo";
import { dateTimePayload, inputText, isUnchanged } from "@/lib/recordIntegrity";

export interface ValueField {
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  obligatorio?: boolean;
}

// Texto inicial de un control a partir del valor que devuelve el backend.
export function textOf(type: string, value: unknown): string {
  return inputText(type, value);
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

  if (type === "DATETIME" || type === "TIMESTAMP") {
    return { ok: true, value: dateTimePayload(type, text) };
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

// Cambios REALES de un formulario de historial: lo que el usuario modifico y ademas difiere del valor actual (una fecha convertida de zona, sin tocar, no es un cambio).
export function editedValues(fields: ValueField[], current: Record<string, unknown>, texts: Record<string, string>, values: Record<string, unknown>): Record<string, unknown> {
  const edited = Object.fromEntries(
    fields
      .filter((field) => !isUnchanged(field.tipo, texts[field.nombre_campo] ?? "", textOf(field.tipo, current[field.nombre_campo])))
      .map((field) => [field.nombre_campo, values[field.nombre_campo]]),
  );

  return changedValues(current, edited);
}

// Valor legible para el resumen y el historial. Con el tipo del campo, un TIMESTAMP (instante) se muestra en hora de Hermosillo; DATE y DATETIME no se convierten.
export function displayValue(value: unknown, type?: string): string {
  if (value === null || value === undefined || value === "") {
    return "—";
  }

  if (typeof value === "boolean") {
    return value ? "Sí" : "No";
  }

  if (type?.toUpperCase() === "TIMESTAMP") {
    return formatInstant(value);
  }

  return String(value);
}
