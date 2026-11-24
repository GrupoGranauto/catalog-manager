// Alineación de columnas de tabla por TIPO de campo (AI DS DataTable): texto a la izquierda; números, montos y porcentajes a la derecha con cifras tabulares. Las fechas se quedan a la
// izquierda (el sistema no define alineación a la derecha para ellas) pero con cifras tabulares para que se alineen entre filas. Módulo puro (sin React) para probarlo con `npm test`.

export type ColumnAlign = "start" | "end";

const NUMERIC_TYPES = new Set(["INT64", "NUMERIC", "FLOAT64", "INTEGER", "FLOAT", "DECIMAL"]);

const TEMPORAL_TYPES = new Set(["DATE", "DATETIME", "TIMESTAMP"]);

export function isNumericType(tipo: string): boolean {
  return NUMERIC_TYPES.has(tipo.toUpperCase());
}

export function isTemporalType(tipo: string): boolean {
  return TEMPORAL_TYPES.has(tipo.toUpperCase());
}

export function alignmentOfType(tipo: string): ColumnAlign {
  return isNumericType(tipo) ? "end" : "start";
}

// Clases de la celda (td) y del encabezado (th) según el tipo.
export function cellAlignClass(tipo: string): string {
  if (isNumericType(tipo)) {
    return "text-right tabular-nums";
  }

  return isTemporalType(tipo) ? "tabular-nums" : "";
}

export function headerAlignClass(tipo: string): string {
  return isNumericType(tipo) ? "text-right" : "";
}
