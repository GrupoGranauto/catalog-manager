// Errores estables del historial por vigencia (`TEMPORAL_*`). Modulo puro (sin React) para probarlo con `npm test`.
//
// Contrato real (backend/app/services/catalog_vigencia.py): `detail = { code, message, rows?, errors?, error_count?, reason? }`. Se mapea por CODIGO; nunca se parsea el texto del servidor.
// Un rechazo ajeno al historial (texto, validacion de FastAPI, red) cae a su mensaje o al de respaldo; jamas se muestra «[object Object]».

import { userDetail } from "./friendlyMessages.ts";

export const TEMPORAL_CODES = {
  VERSION_CONFLICT: "TEMPORAL_VERSION_CONFLICT",
  VERSION_REQUIRED: "TEMPORAL_VERSION_REQUIRED",
  INVALID_EFFECTIVE_DATE: "TEMPORAL_INVALID_EFFECTIVE_DATE",
  ALREADY_CLOSED: "TEMPORAL_ALREADY_CLOSED",
  ALREADY_OPEN: "TEMPORAL_ALREADY_OPEN",
  CONFIGURATION_IMMUTABLE: "TEMPORAL_CONFIGURATION_IMMUTABLE",
  CONFIGURATION_INVALID: "TEMPORAL_CONFIGURATION_INVALID",
  ENTITY_EXISTS: "TEMPORAL_ENTITY_EXISTS",
  ENTITY_NOT_FOUND: "TEMPORAL_ENTITY_NOT_FOUND",
  KEY_CHANGE_NOT_ALLOWED: "TEMPORAL_KEY_CHANGE_NOT_ALLOWED",
  DELETE_NOT_ALLOWED: "TEMPORAL_DELETE_NOT_ALLOWED",
  RECORD_OPERATION_REQUIRED: "TEMPORAL_RECORD_OPERATION_REQUIRED",
  INPUT_INVALID: "TEMPORAL_INPUT_INVALID",
  IMPORT_NOT_SUPPORTED: "TEMPORAL_IMPORT_NOT_SUPPORTED",
  IMPORT_DUPLICATE_KEY: "TEMPORAL_IMPORT_DUPLICATE_KEY",
  IMPORT_RESERVED_COLUMN: "TEMPORAL_IMPORT_RESERVED_COLUMN",
  IMPORT_MISSING_KEY: "TEMPORAL_IMPORT_MISSING_KEY",
  IMPORT_INVALID_ROWS: "TEMPORAL_IMPORT_INVALID_ROWS",
  IMPORT_TOO_LARGE: "TEMPORAL_IMPORT_TOO_LARGE",
  EXPORT_MODE_INVALID: "TEMPORAL_EXPORT_MODE_INVALID",
  SERIALIZATION_CONFLICT: "TEMPORAL_SERIALIZATION_CONFLICT",
  VIEW_STALE: "TEMPORAL_VIEW_STALE",
  INVARIANT_VIOLATION: "TEMPORAL_INVARIANT_VIOLATION",
  MODE_INVALID: "TEMPORAL_MODE_INVALID",
  OBJECTIVES_NOT_SUPPORTED: "TEMPORAL_OBJECTIVES_NOT_SUPPORTED",
  IMAGES_NOT_SUPPORTED: "TEMPORAL_IMAGES_NOT_SUPPORTED",
  NOT_HISTORIC: "TEMPORAL_NOT_HISTORIC",
} as const;

export type TemporalCode = (typeof TEMPORAL_CODES)[keyof typeof TEMPORAL_CODES];

// Mensajes funcionales (lenguaje de negocio) por codigo.
export const TEMPORAL_MESSAGES: Record<TemporalCode, string> = {
  TEMPORAL_VERSION_CONFLICT: "Este registro cambió mientras lo editabas. No se guardó nada: revisa los datos actualizados e inténtalo de nuevo.",
  TEMPORAL_VERSION_REQUIRED: "Este campo genera una nueva vigencia: usa «Nueva vigencia» en lugar de editar el registro.",
  TEMPORAL_INVALID_EFFECTIVE_DATE: "La fecha indicada no es válida para esta operación. Revisa que sea posterior al inicio de la vigencia actual y que no se cruce con otras vigencias.",
  TEMPORAL_ALREADY_CLOSED: "El registro ya está dado de baja.",
  TEMPORAL_ALREADY_OPEN: "El registro ya está vigente: no se puede reingresar.",
  TEMPORAL_CONFIGURATION_IMMUTABLE: "La clave de negocio y los campos que generan nueva vigencia ya no se pueden cambiar porque la tabla física existe.",
  TEMPORAL_CONFIGURATION_INVALID: "La configuración de vigencia no es válida. Define al menos una clave de negocio y no repitas campos entre clave y nueva vigencia.",
  TEMPORAL_ENTITY_EXISTS: "Ya existe un registro con esa clave de negocio. Usa «Nueva vigencia» o «Reingresar» sobre el existente.",
  TEMPORAL_ENTITY_NOT_FOUND: "No se encontró el registro indicado. Es posible que ya no exista: recarga la lista.",
  TEMPORAL_KEY_CHANGE_NOT_ALLOWED: "La clave de negocio no se puede modificar.",
  TEMPORAL_DELETE_NOT_ALLOWED: "En un catálogo con historial los registros no se eliminan: usa «Dar de baja».",
  TEMPORAL_RECORD_OPERATION_REQUIRED: "En un catálogo con historial usa la operación de historial correspondiente.",
  TEMPORAL_INPUT_INVALID: "Los datos enviados no son válidos. Revisa la fecha y los valores.",
  TEMPORAL_IMPORT_NOT_SUPPORTED: "Este modo de importación no está disponible en catálogos históricos: solo se crean entidades nuevas con una fecha efectiva común.",
  TEMPORAL_IMPORT_DUPLICATE_KEY: "El archivo repite la clave de negocio en más de una fila. No se importó nada.",
  TEMPORAL_IMPORT_RESERVED_COLUMN: "El archivo incluye columnas de vigencia o internas que administra el sistema. Quítalas e inténtalo de nuevo.",
  TEMPORAL_IMPORT_MISSING_KEY: "Hay filas sin clave de negocio. No se importó nada.",
  TEMPORAL_IMPORT_INVALID_ROWS: "El archivo tiene filas no válidas o está vacío. No se importó nada.",
  TEMPORAL_IMPORT_TOO_LARGE: "El archivo supera el máximo de 5,000 filas para una importación histórica. Divídelo en varios archivos.",
  TEMPORAL_EXPORT_MODE_INVALID: "El modo de exportación no es válido. Elige «Estado actual» o «Historial completo».",
  TEMPORAL_SERIALIZATION_CONFLICT: "La operación coincidió con otro cambio. Intenta nuevamente.",
  TEMPORAL_VIEW_STALE: "La vista del estado vigente está desactualizada. Un administrador debe usar «Actualizar tabla».",
  TEMPORAL_INVARIANT_VIOLATION: "La operación se canceló porque habría dejado el historial inconsistente. No se guardó nada.",
  TEMPORAL_MODE_INVALID: "El modo de vigencia no es válido. Elige «Actual» o «Histórico».",
  TEMPORAL_OBJECTIVES_NOT_SUPPORTED: "Un catálogo de objetivos no puede tener historial por vigencia.",
  TEMPORAL_IMAGES_NOT_SUPPORTED: "Un catálogo con historial por vigencia no admite imágenes.",
  TEMPORAL_NOT_HISTORIC: "Esta operación solo está disponible en catálogos con historial por vigencia.",
};

export const MSG_TEMPORAL_FALLBACK = "No se pudo completar la operación. Intenta de nuevo.";

export type TemporalFailureKind =
  // Version obsoleta: alguien cambio la entidad. Se recarga y se pide revisar; nunca se sobrescribe.
  | "stale"
  // Choque de concurrencia del motor (no es validacion): reintentable a mano.
  | "serialization"
  // La vista del estado vigente necesita «Actualizar tabla».
  | "view-stale"
  // Resto de rechazos con codigo estable (validacion, estado, importacion...).
  | "rejection"
  // Rechazo sin codigo temporal (texto, permisos, red).
  | "other";

export interface TemporalFailure {
  kind: TemporalFailureKind;
  code: string | null;
  message: string;
  status: number;
  // Detalle de importacion: numeros de fila (clave repetida / vacia) y primeros errores por fila.
  rows: number[];
  errors: string[];
  errorCount: number;
}

const isTemporalCode = (code: unknown): code is TemporalCode => typeof code === "string" && Object.prototype.hasOwnProperty.call(TEMPORAL_MESSAGES, code);

function kindOf(code: string | null): TemporalFailureKind {
  if (code === TEMPORAL_CODES.VERSION_CONFLICT) {
    return "stale";
  }

  if (code === TEMPORAL_CODES.SERIALIZATION_CONFLICT) {
    return "serialization";
  }

  if (code === TEMPORAL_CODES.VIEW_STALE) {
    return "view-stale";
  }

  return code ? "rejection" : "other";
}

const numbers = (value: unknown): number[] => (Array.isArray(value) ? value.filter((item): item is number => typeof item === "number") : []);
const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : []);

// `body` es el JSON de la respuesta de error (o null si no hubo cuerpo). El mensaje sale del CODIGO; el texto del servidor solo se usa si no hay codigo conocido.
export function parseTemporalFailure(status: number, body: unknown, fallback: string = MSG_TEMPORAL_FALLBACK): TemporalFailure {
  const detail = typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : undefined;
  const info = typeof detail === "object" && detail !== null && !Array.isArray(detail) ? (detail as Record<string, unknown>) : null;
  const code = info && isTemporalCode(info.code) ? info.code : null;

  let message = fallback;

  if (code) {
    message = TEMPORAL_MESSAGES[code];
  } else if (typeof detail === "string" && detail) {
    message = userDetail(detail, fallback);
  } else if (info && typeof info.message === "string" && info.message) {
    message = userDetail(info.message, fallback);
  } else if (Array.isArray(detail)) {
    message = "Los datos enviados no son válidos.";
  } else if (status >= 500) {
    message = "Ocurrió un error inesperado. Intenta de nuevo.";
  }

  return {
    kind: kindOf(code),
    code,
    message,
    status,
    rows: numbers(info?.rows),
    errors: strings(info?.errors),
    errorCount: typeof info?.error_count === "number" ? info.error_count : strings(info?.errors).length,
  };
}

// Lee la respuesta de error de `fetch` sin romperse si no es JSON.
export async function readTemporalFailure(response: Response, fallback?: string): Promise<TemporalFailure> {
  const body = await response.json().catch(() => null);

  return parseTemporalFailure(response.status, body, fallback);
}

// Un conflicto de version obsoleta exige recargar la entidad antes de reintentar.
export const needsReload = (failure: TemporalFailure): boolean => failure.kind === "stale" || failure.code === TEMPORAL_CODES.ENTITY_NOT_FOUND;

// Resumen corto de filas para la importacion: «filas 3, 7 y 9».
export function rowsText(rows: number[]): string {
  if (rows.length === 0) {
    return "";
  }

  const shown = rows.slice(0, 8).join(", ");

  return rows.length > 8 ? `filas ${shown} y ${rows.length - 8} más` : `fila${rows.length > 1 ? "s" : ""} ${shown}`;
}
