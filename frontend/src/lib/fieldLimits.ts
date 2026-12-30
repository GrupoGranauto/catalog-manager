// Limites de entrada de los campos de un catalogo (docs/validacion-campos.md): STRING 120 caracteres, INT64 y NUMERIC 12 digitos.
//
// Este modulo REPITE en el navegador la regla del backend (app/services/field_limits.py) para avisar antes de enviar; la fuente de verdad es el backend, que rechaza igual una
// peticion directa. Misma definicion y mismos casos de prueba:
//   * caracteres = puntos de codigo Unicode (Array.from), nunca bytes ni unidades UTF-16; no se trunca nunca.
//   * digitos = los de la representacion numerica canonica: el signo y el punto no cuentan; los ceros a la izquierda de la parte entera no cuentan; los decimales escritos si.
//   * la notacion cientifica no se acepta en la interfaz manual.
//
// Modulo puro (sin React) para probarlo con `npm test`.

export const STRING_MAX_LENGTH = 120;
export const NUMERIC_MAX_DIGITS = 12;

export type LimitKind = "length" | "digits";

const PLAIN_NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)$/;
const PLAIN_INTEGER = /^[+-]?\d+$/;

export const MSG_NOT_INTEGER = "Ingresa un número entero (sin decimales ni notación científica).";
export const MSG_NOT_NUMBER = "Ingresa un número válido (con punto decimal, sin notación científica).";

// Caracteres Unicode del texto (no bytes, no unidades UTF-16: un emoji cuenta 1, igual que len() de Python).
export function stringLength(text: string): number {
  return Array.from(text).length;
}

export function isPlainNumber(text: string): boolean {
  return PLAIN_NUMBER.test(text.trim());
}

export function isPlainInteger(text: string): boolean {
  return PLAIN_INTEGER.test(text.trim());
}

// Digitos de un numero escrito en notacion plana; null si no lo es.
export function digitCount(text: string): number | null {
  const trimmed = text.trim();

  if (!PLAIN_NUMBER.test(trimmed)) {
    return null;
  }

  const [integerPart, fractionPart = ""] = trimmed.replace(/^[+-]/, "").split(".");

  return integerPart.replace(/^0+/, "").length + fractionPart.length;
}

// Que limite excede el texto de un campo de ese tipo (null si cumple o el tipo no tiene limite).
export function limitExceeded(fieldType: string, text: string, maxLength: number = STRING_MAX_LENGTH): LimitKind | null {
  const type = fieldType.toUpperCase();

  if (type === "STRING") {
    return stringLength(text) > maxLength ? "length" : null;
  }

  if (type === "INT64" || type === "NUMERIC") {
    const digits = digitCount(text);

    return digits !== null && digits > NUMERIC_MAX_DIGITS ? "digits" : null;
  }

  return null;
}

export function limitMessage(label: string, kind: LimitKind, maxLength: number = STRING_MAX_LENGTH): string {
  return kind === "length"
    ? `El campo "${label}" permite un máximo de ${maxLength} caracteres.`
    : `El campo "${label}" permite un máximo de ${NUMERIC_MAX_DIGITS} dígitos.`;
}

export function stringCounter(text: string, maxLength: number = STRING_MAX_LENGTH): string {
  return `${stringLength(text)} / ${maxLength}`;
}

// Aviso local cuando la captura se recorto al maximo (no es un error: el valor ya es valido).
export function maxLengthNotice(maxLength: number = STRING_MAX_LENGTH): string {
  return `Máximo ${maxLength} caracteres.`;
}

export interface ClampResult {
  value: string;
  // Posicion del cursor (unidades UTF-16, la que usa setSelectionRange) tras el recorte.
  caret: number;
  clamped: boolean;
}

// Impide que escribir, pegar o autocompletar deje en el estado mas caracteres que el maximo. Se mide en puntos de codigo (igual que el backend), por eso no se usa el atributo nativo
// maxLength: cuenta unidades UTF-16 y rechazaria un texto valido con emoji. Lo que sobra se quita del TEXTO INSERTADO (el que termina en el cursor), nunca del final del valor previo:
// escribir en medio de un valor de 60 no borra su ultimo caracter, y pegar 100 en un campo vacio deja 60.
// Un dato anterior al limite (previous mas largo que el maximo) no se trunca ni se bloquea al reducirlo: solo se impide que CREZCA.
export function clampInput(next: string, previous: string, caret: number | null, maxLength: number = STRING_MAX_LENGTH): ClampResult {
  const chars = Array.from(next);
  const unchanged: ClampResult = { value: next, caret: caret ?? next.length, clamped: false };

  if (chars.length <= maxLength || chars.length <= stringLength(previous)) {
    return unchanged;
  }

  const excess = chars.length - Math.max(maxLength, stringLength(previous));
  const caretChars = caret === null ? chars.length : Array.from(next.slice(0, caret)).length;
  const removeFrom = Math.max(0, caretChars - excess);
  const removed = caretChars - removeFrom;

  chars.splice(removeFrom, removed);

  if (removed < excess) {
    chars.length -= excess - removed;
  }

  return { value: chars.join(""), caret: chars.slice(0, removeFrom).join("").length, clamped: true };
}

export type NumericParse = { ok: true; value: number } | { ok: false; message: string };

// Texto del campo -> numero exacto para enviar al backend. Nada se convierte en silencio: parseInt("1e3") daba 1; aqui un formato no admitido es un error.
export function parseNumericInput(fieldType: string, text: string): NumericParse {
  const type = fieldType.toUpperCase();

  if (type === "INT64") {
    return isPlainInteger(text) ? { ok: true, value: Number(text.trim()) } : { ok: false, message: MSG_NOT_INTEGER };
  }

  return isPlainNumber(text) ? { ok: true, value: Number(text.trim()) } : { ok: false, message: MSG_NOT_NUMBER };
}

// Mensaje de error de un campo con el texto actual (null si es valido o esta vacio: la obligatoriedad es otra validacion).
export function fieldInputError(label: string, fieldType: string, text: string, maxLength: number = STRING_MAX_LENGTH): string | null {
  const type = fieldType.toUpperCase();

  if (text.trim() === "") {
    return null;
  }

  if (type === "INT64" || type === "NUMERIC") {
    const parsed = parseNumericInput(type, text);

    if (!parsed.ok) {
      return parsed.message;
    }
  }

  const exceeded = limitExceeded(type, text, maxLength);

  return exceeded ? limitMessage(label, exceeded, maxLength) : null;
}

// En una edicion solo se valida lo que el usuario cambio: un valor existente (anterior al limite) que sigue igual no obliga a corregirlo.
export function needsValidation(mode: "create" | "edit", text: string, initialText: string): boolean {
  return mode === "create" || text !== initialText;
}
