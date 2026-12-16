// Integridad de los formularios de registros. Modulo puro (sin React) para probarlo con `npm test`.
//
// TIMESTAMP es un INSTANTE: se almacena en UTC y se captura en la zona de negocio, America/Hermosillo (UTC-7 fijo, sin horario de verano, igual que el backend). Hoy ninguna organizacion
// tiene zona propia configurada; si llegara a existir, entra por aqui. DATETIME es hora civil sin zona: no se convierte. Las columnas tecnicas de fecha no pasan por estos formularios.

export const MSG_TIMESTAMP_HINT = "Hora de Hermosillo (UTC−7).";

const OFFSET_HOURS = -7;
const OFFSET = "-07:00";

const isDateTime = (type: string) => type === "DATETIME" || type === "TIMESTAMP";

// "2026-01-31T14:30" y "2026-01-31 14:30:00.123" son el mismo valor de control (el navegador reescribe a la forma corta): una sola forma, con segundos.
function canonicalLocal(value: string): string {
  const match = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(:\d{2})?(?:\.\d+)?$/.exec(value);

  return match ? `${match[1]}T${match[2]}${match[3] ?? ":00"}` : "";
}

// Texto del control para un valor devuelto por el backend. Un `datetime-local` no acepta zona ni mas de 3 decimales (quedaria vacio): el TIMESTAMP se pasa a hora de Hermosillo y los
// decimales no se muestran (un valor sin modificar no se reenvia, asi que no se pierden).
export function inputText(type: string, value: unknown): string {
  const kind = type.toUpperCase();

  if (kind === "BOOL") {
    return value === true ? "true" : value === false ? "false" : "";
  }

  if (value === null || value === undefined) {
    return "";
  }

  const text = String(value);

  if (kind === "DATETIME") {
    return canonicalLocal(text);
  }

  if (kind === "TIMESTAMP") {
    // El backend siempre devuelve la zona; un valor sin ella ya es UTC (asi lo interpreta BigQuery).
    const instant = Date.parse(/(Z|[+-]\d{2}:?\d{2})$/.test(text) ? text : `${text}Z`);

    return Number.isNaN(instant) ? "" : new Date(instant + OFFSET_HOURS * 3_600_000).toISOString().slice(0, 19);
  }

  return text;
}

// ¿El control conserva el valor con el que se abrio? Solo lo que cambia se envia. Un `input` elimina los saltos de linea: eso no es un cambio del usuario.
export function isUnchanged(type: string, text: string, initial: string): boolean {
  if (isDateTime(type.toUpperCase())) {
    return canonicalLocal(text) === canonicalLocal(initial);
  }

  return text.replace(/[\r\n]/g, "") === initial.replace(/[\r\n]/g, "");
}

// Valor que viaja al backend para un control de fecha y hora con texto.
export function dateTimePayload(type: string, text: string): string {
  const local = canonicalLocal(text);

  if (!local) {
    return text;
  }

  return type.toUpperCase() === "TIMESTAMP" ? new Date(`${local}${OFFSET}`).toISOString().replace(".000Z", "Z") : local;
}

// `step=1`: sin el, un valor con segundos bloquea el envio con la validacion nativa.
export const stepOf = (type: string): number | "any" | undefined => (isDateTime(type.toUpperCase()) ? 1 : type.toUpperCase() === "NUMERIC" ? "any" : undefined);

// --- alta -------------------------------------------------------------------------------------------------------------------------------------

export const MSG_CREATE_UNCONFIRMED =
  "No pudimos confirmar si el registro se guardó. Para no duplicarlo, no vuelvas a enviarlo: revisa la lista del catálogo y, solo si no aparece, captúralo de nuevo.";

export const MSG_RETRY_IMAGE = "Vuelve a guardar para reintentar; no se creará otro registro.";

// Con estos estados el servidor (o un intermediario) pudo haber aplicado el alta antes de fallar.
export const isAmbiguousStatus = (status: number): boolean => status >= 500 || status === 408;

// --- validacion por campo ---------------------------------------------------------------------------------------------------------------------

export const requiredFieldMessage = (label: string) => `${label} es obligatorio.`;

export const unreadableValueMessage = (label: string) => `${label}: el valor está incompleto o no es válido.`;

// --- imagen obligatoria -----------------------------------------------------------------------------------------------------------------------

export const MSG_REQUIRED_IMAGE_SERVER =
  "El servidor todavía no permite crear registros con una imagen obligatoria. No se creó ningún registro. Pide a un administrador que revise la configuración del campo.";

export const requiredImageMessage = (label: string) => `${label}: la imagen es obligatoria. Selecciona una foto antes de guardar.`;

export const unverifiedImageMessage = (label: string) => `${label}: No pudimos comprobar la foto actual. No se guardó nada: vuelve a intentarlo o selecciona una foto nueva.`;

// Rechazo del contrato actual (`create_record` exige un valor en TODO campo obligatorio, tambien IMAGEN, antes de que exista el registro al que subir el archivo).
export const isRequiredImageRejection = (message: string, imageNames: string[]): boolean =>
  imageNames.some((name) => message === `Campo obligatorio vacio: ${name}` || message === `Campo obligatorio faltante: ${name}`);
