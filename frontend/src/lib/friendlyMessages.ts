// Mensajes para la persona usuaria (modulo puro). El detalle tecnico NUNCA se muestra: se queda en los registros del servidor. Un texto del backend solo se conserva si ya es un mensaje
// escrito para personas (sin rastros de BigQuery, SQL, rutas, proyectos ni excepciones).

export const MSG_GENERIC = "No se pudo completar la acción. Inténtalo de nuevo.";
export const MSG_NETWORK = "No pudimos conectar con el servidor. Revisa tu conexión e inténtalo de nuevo.";
export const MSG_SERVER = "Tuvimos un problema de nuestro lado. Inténtalo de nuevo en unos momentos.";
export const MSG_SESSION = "Tu sesión terminó. Inicia sesión de nuevo para continuar.";
export const MSG_FORBIDDEN = "No tienes permiso para realizar esta acción.";
export const MSG_NOT_FOUND = "No encontramos lo que buscas. Puede que ya no esté disponible.";
export const MSG_BUSY = "Estás haciendo muchas solicitudes. Espera un momento e inténtalo de nuevo.";
export const MSG_CHANGED = "La información cambió mientras trabajabas. Actualiza la página e inténtalo de nuevo.";
export const MSG_INVALID = "Revisa los datos capturados e inténtalo de nuevo.";

// Solo rastros de una excepcion o de una consulta SIN traducir. Los nombres de tabla o dataset en un mensaje ya redactado para administradores no son un rastro: el backend es quien decide
// que rol los recibe (VIEWER y EDITOR nunca los reciben).
const TECHNICAL = /googleapi|google\.cloud|traceback|exception|\bselect\s.+\sfrom\b|\b[45]\d\d\s+(get|post|put|patch|delete)\b|internal server error|errno|nonetype|keyerror|typeerror|\bat\s+\S+\.(py|js|ts)\b/i;

export function isTechnicalText(text: string): boolean {
  return TECHNICAL.test(text);
}

function safeDetail(detail: unknown): string | null {
  if (typeof detail !== "string") {
    return null;
  }

  const text = detail.trim();

  return text !== "" && text.length <= 300 && !isTechnicalText(text) ? text : null;
}

// Texto del backend para mostrar tal cual si ya esta escrito para personas; si no, el mensaje propio de la pantalla. Nunca deja pasar rastros tecnicos.
export function userDetail(detail: unknown, fallback: string): string {
  return safeDetail(detail) ?? fallback;
}

// Mensaje amigable segun el codigo HTTP (0 = sin respuesta) y, si ya viene redactado para personas, el detalle del backend.
export function friendlyMessage(status: number, detail?: unknown, fallback: string = MSG_GENERIC): string {
  const own = safeDetail(detail);

  if (status === 0) {
    return MSG_NETWORK;
  }

  if (status === 401) {
    return MSG_SESSION;
  }

  if (status === 403) {
    return own ?? MSG_FORBIDDEN;
  }

  if (status === 404) {
    return own ?? MSG_NOT_FOUND;
  }

  if (status === 429) {
    return MSG_BUSY;
  }

  if (status >= 500) {
    return own ?? MSG_SERVER;
  }

  if (status === 409) {
    return own ?? MSG_CHANGED;
  }

  if (Array.isArray(detail)) {
    return MSG_INVALID;
  }

  return own ?? (status === 400 || status === 422 ? MSG_INVALID : fallback);
}

// Lee el cuerpo de una respuesta fallida y devuelve el mensaje para mostrar.
export async function friendlyFromResponse(response: Response, fallback?: string): Promise<string> {
  let detail: unknown;

  try {
    detail = ((await response.json()) as { detail?: unknown }).detail;
  } catch {
    detail = undefined;
  }

  return friendlyMessage(response.status, detail, fallback);
}
