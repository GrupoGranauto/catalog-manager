// Tipos de campo y su tipo fisico en BigQuery. Modulo puro (sin React) para probarlo con `npm test`.
//
// Espejo de backend/app/utils/sql_identifiers.py (SQL_TYPES): una prueba compara ambos. Una vez que un campo tiene columna fisica su tipo NO se puede cambiar (el backend responde 409
// y esta pantalla lo muestra de solo lectura); la unica excepcion es REPARAR un campo que ya quedo con otro tipo que su columna, que solo puede volver a un tipo compatible con ella.

export const FIELD_TYPES = ["STRING", "INT64", "NUMERIC", "BOOL", "DATE", "DATETIME", "TIMESTAMP", "IMAGEN"] as const;

export type FieldType = (typeof FIELD_TYPES)[number];

export const SQL_TYPE_OF: Record<FieldType, string> = {
  STRING: "STRING",
  INT64: "INT64",
  NUMERIC: "NUMERIC",
  BOOL: "BOOL",
  DATE: "DATE",
  DATETIME: "DATETIME",
  TIMESTAMP: "TIMESTAMP",
  IMAGEN: "STRING",
};

// Nombres amigables para la interfaz: el usuario no necesita conocer los tipos de BigQuery, pero el tipo que se envia al backend sigue siendo el del codigo. Decimal es NUMERIC
// (no hay FLOAT64 en el backend).
export const FIELD_TYPE_SHORT: Record<FieldType, string> = {
  STRING: "Texto",
  INT64: "Entero",
  NUMERIC: "Decimal",
  BOOL: "Sí / No",
  DATE: "Fecha",
  DATETIME: "Fecha y hora",
  TIMESTAMP: "Timestamp",
  IMAGEN: "Imagen",
};

// "Texto" (resumen compacto). Un tipo desconocido se muestra tal cual.
export function fieldTypeShort(tipo: string): string {
  const key = tipo.toUpperCase() as FieldType;

  return FIELD_TYPE_SHORT[key] ?? tipo;
}

// "Texto (STRING)": nombre amigable y tipo real entre parentesis.
export function fieldTypeLabel(tipo: string): string {
  const key = tipo.toUpperCase() as FieldType;

  return FIELD_TYPE_SHORT[key] ? `${FIELD_TYPE_SHORT[key]} (${key})` : tipo;
}

export const MSG_TYPE_LOCKED = "El tipo de dato no puede modificarse después de crear la tabla física.";
export const MSG_TYPE_REPAIR = "El tipo de este campo no coincide con su columna física. Solo puedes volver a un tipo compatible con la columna.";

export type TypeLock = "free" | "locked" | "repair";

export interface TableStatusForTypes {
  physical_fields: string[];
  type_mismatches: { field: string; expected: string; actual: string }[];
}

// ¿Se puede cambiar el tipo de este campo? free = aun no tiene columna fisica; locked = tiene columna y coincide; repair = tiene columna pero la definicion no coincide.
export function typeLockOf(fieldName: string, status: TableStatusForTypes | null | undefined): { lock: TypeLock; actual: string | null } {
  const name = fieldName.toUpperCase();

  if (!status || !status.physical_fields.some((item) => item.toUpperCase() === name)) {
    return { lock: "free", actual: null };
  }

  const mismatch = status.type_mismatches.find((item) => item.field.toUpperCase() === name);

  return mismatch ? { lock: "repair", actual: mismatch.actual } : { lock: "locked", actual: null };
}

// Tipos permitidos al reparar: los que usan la misma columna fisica.
export function typesCompatibleWith(actualSqlType: string): FieldType[] {
  return FIELD_TYPES.filter((type) => SQL_TYPE_OF[type] === actualSqlType);
}

// Tipo que se envia: con el tipo bloqueado siempre el actual (un select deshabilitado no viaja en el formulario).
export function typeToSend(lock: TypeLock, currentType: string, chosen: string | null): string {
  return lock === "locked" ? currentType.toUpperCase() : (chosen || currentType).toUpperCase();
}

export const isImageType = (type: string): boolean => type.toUpperCase() === "IMAGEN";
