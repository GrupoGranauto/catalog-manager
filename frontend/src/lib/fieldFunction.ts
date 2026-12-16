// Funcion convencional de un campo (estatus, fecha de baja, foto). El backend la manda en `funcion` porque VIEWER y EDITOR no reciben el nombre fisico de la columna (reciben un alias); ADMIN
// y SUPER_ADMIN conservan el nombre real, con el que se reconoce igual que siempre. Modulo puro.
export type FieldFunction = "estatus" | "fecha_baja" | "foto";

const BY_NAME: Record<string, FieldFunction> = { ESTATUS: "estatus", FECHA_BAJA: "fecha_baja", FOTO: "foto" };

export function fieldFunction(field: { nombre_campo: string; funcion?: string | null }): FieldFunction | null {
  if (field.funcion === "estatus" || field.funcion === "fecha_baja" || field.funcion === "foto") {
    return field.funcion;
  }

  return BY_NAME[field.nombre_campo] ?? null;
}

// Nombre fisico solo para quien puede verlo: el alias de un rol restringido no es informacion para la persona.
export function technicalName(field: { nombre_campo: string }, canSee: boolean): string | null {
  return canSee ? field.nombre_campo : null;
}
