// Superficie de trabajo de una pantalla de registro (AI DS, sección 21): la tarjeta se dimensiona según su contenido y se alinea a la izquierda.
// Formulario corto (hasta 6 campos de datos, sin contar imágenes): 720 px; extenso: hasta 960 px.
export const NARROW_SURFACE_MAX_FIELDS = 6;

export function recordSurface(fields: ReadonlyArray<{ tipo: string }>): { kind: "narrow" | "work"; className: string } {
  const dataFieldCount = fields.filter((field) => field.tipo.toUpperCase() !== "IMAGEN").length;

  return dataFieldCount <= NARROW_SURFACE_MAX_FIELDS
    ? { kind: "narrow", className: "max-w-180" }
    : { kind: "work", className: "max-w-240" };
}
