// MOT-03: America/Hermosillo (UTC-7 fijo, sin horario de verano; igual que el backend y el formulario de recordIntegrity). Modulo puro (sin React) para probarlo con `npm test`.
//
// Un TIMESTAMP es un INSTANTE: el backend lo guarda y lo devuelve en UTC (con zona). Aqui solo se cambia COMO SE MUESTRA; el valor nunca se modifica. DATE y DATETIME son fechas y horas civiles:
// no pasan por este modulo. Un texto sin zona se toma como UTC (asi lo interpreta BigQuery), igual que `inputText` en recordIntegrity.

export const BUSINESS_ZONE = "America/Hermosillo";

const OFFSET_MS = -7 * 3_600_000;
const HAS_ZONE = /(Z|[+-]\d{2}:?\d{2})$/;

// Milisegundos del instante, o null si el valor no es una fecha y hora legible.
export function instantMs(value: unknown): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }

  const text = String(value).trim();
  const ms = Date.parse(HAS_ZONE.test(text) ? text : `${text}Z`);

  return Number.isNaN(ms) ? null : ms;
}

// `AAAA-MM-DD HH:MM:SS` de Hermosillo. Un valor que no se puede leer se devuelve tal cual (nunca se oculta).
export function formatInstant(value: unknown): string {
  const ms = instantMs(value);

  return ms === null ? String(value ?? "") : new Date(ms + OFFSET_MS).toISOString().slice(0, 19).replace("T", " ");
}

// Dia calendario (`AAAA-MM-DD`) de Hermosillo, o null si el valor no es una fecha y hora.
export function instantDay(value: unknown): string | null {
  const ms = instantMs(value);

  return ms === null ? null : new Date(ms + OFFSET_MS).toISOString().slice(0, 10);
}

// Fecha y hora en el formato local del navegador (idioma del usuario) pero en hora de Hermosillo. `fallback` si el valor no se puede leer.
export function formatInstantLocale(value: unknown, locale?: string | string[], options?: Intl.DateTimeFormatOptions, fallback = ""): string {
  const ms = instantMs(value);

  return ms === null ? fallback : new Date(ms).toLocaleString(locale, { ...options, timeZone: BUSINESS_ZONE });
}
