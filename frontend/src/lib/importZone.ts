// MOT-03: zona de origen de las fechas y horas sin desfase de un archivo. El servidor la pide con un codigo estable; nunca se preselecciona.

export const SOURCE_ZONE_REQUIRED = "IMPORT_SOURCE_ZONE_REQUIRED";

export const SOURCE_ZONES = [
  { value: "America/Hermosillo", label: "Hermosillo (UTC-7)" },
  { value: "UTC", label: "UTC" },
] as const;

export const MSG_CHOOSE_SOURCE_ZONE = "Elige la zona de origen para continuar.";

export const zoneLabel = (zone: string): string => SOURCE_ZONES.find((item) => item.value === zone)?.label ?? zone;

// `body` es el JSON de una respuesta de error (o null).
export function isSourceZoneRequired(body: unknown): boolean {
  const detail = typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : undefined;

  return typeof detail === "object" && detail !== null && (detail as { code?: unknown }).code === SOURCE_ZONE_REQUIRED;
}

// Pedida la zona, solo se muestra mientras alguna columna en uso sea de fecha y hora. Sin analisis todavia, se muestra. La eleccion se conserva aunque se oculte.
export const mappingUsesInstant = (fields: ReadonlyArray<{ nombre_campo: string; tipo: string }> | undefined, mapping: Record<string, number | null>): boolean =>
  !fields || fields.some((field) => field.tipo === "TIMESTAMP" && mapping[field.nombre_campo] != null);

export const columnsUseInstant = (columns: ReadonlyArray<{ tipo: string; incluir: boolean }> | null): boolean =>
  !columns || columns.some((column) => column.incluir && column.tipo === "TIMESTAMP");
