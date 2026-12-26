// Gate de acceso a la plataforma (frontend). Modulo puro (sin dependencias de React ni de Firebase) para poder probarlo con `npm test`.
//
// Dos cosas distintas:
//   * autenticado por Firebase  -> Google acepto a la persona (hay `user`);
//   * autorizado en Catalog Manager -> el backend respondio 200 a /auth/me (hay `appUser`).
// La aplicacion interna (AppShell, barra lateral, organizaciones, catalogos) solo se monta con lo segundo.
//
// Solo el 403 con codigo ACCESS_NOT_AUTHORIZED saca al usuario de la plataforma. Un 403 de recurso NO cierra la sesion:
//   * CATALOG_ACCESS_DENIED: la cuenta sigue dentro, pero no tiene ese catalogo -> "Acceso denegado";
//   * detalle de texto (otra organizacion, rol insuficiente) -> "Acceso denegado".
// La autorizacion real vive en el backend: aqui solo se clasifica la respuesta; no hay una segunda matriz de permisos.

export const ACCESS_NOT_AUTHORIZED = "ACCESS_NOT_AUTHORIZED";
export const CATALOG_ACCESS_DENIED = "CATALOG_ACCESS_DENIED";
export const ACCESS_DENIED_PATH = "/acceso-denegado";
export const ACCESS_DENIED_MESSAGE = "Tu cuenta no tiene acceso autorizado a Catalog Manager.";
export const ACCESS_DENIED_EVENT = "catalog-manager:access-denied";
export const LOGIN_PATH = "/login";
export const LOGIN_DENIED_PATH = "/login?acceso=denegado";

export type ForbiddenKind = "platform" | "catalog" | "resource" | null;

// "password": sigue con la contrasena inicial; se queda en /login hasta cambiarla.
export type Bootstrap = "checking" | "authorized" | "denied" | "error" | "password";
export type AuthView = "loading" | "login" | "app" | "error";

export interface AuthState {
  initialized: boolean;
  hasFirebaseUser: boolean;
  bootstrap: Bootstrap;
}

export function isAccessNotAuthorized(status: number, body: unknown): boolean {
  if (status !== 403 || typeof body !== "object" || body === null) {
    return false;
  }

  const detail = (body as { detail?: unknown }).detail;

  return (
    typeof detail === "object" &&
    detail !== null &&
    (detail as { code?: unknown }).code === ACCESS_NOT_AUTHORIZED
  );
}

// Clasifica un 403: "platform" = sacar de Catalog Manager; "catalog" / "resource" = mantener la sesion y mostrar acceso denegado.
export function forbiddenKind(status: number, body: unknown): ForbiddenKind {
  if (status !== 403) {
    return null;
  }

  if (isAccessNotAuthorized(status, body)) {
    return "platform";
  }

  const detail =
    typeof body === "object" && body !== null
      ? (body as { detail?: unknown }).detail
      : undefined;

  if (
    typeof detail === "object" &&
    detail !== null &&
    (detail as { code?: unknown }).code === CATALOG_ACCESS_DENIED
  ) {
    return "catalog";
  }

  return "resource";
}

// Lee el cuerpo de una copia: la respuesta original sigue disponible para quien la llamo.
export async function isAccessNotAuthorizedResponse(response: {
  status: number;
  clone: () => { json: () => Promise<unknown> };
}): Promise<boolean> {
  if (response.status !== 403) {
    return false;
  }

  try {
    return isAccessNotAuthorized(response.status, await response.clone().json());
  } catch {
    return false;
  }
}

export const PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED";

export async function isPasswordChangeRequired(response: {
  status: number;
  clone: () => { json: () => Promise<unknown> };
}): Promise<boolean> {
  if (response.status !== 403) {
    return false;
  }

  try {
    const body = (await response.clone().json()) as { detail?: { code?: unknown } } | null;

    return body?.detail?.code === PASSWORD_CHANGE_REQUIRED;
  } catch {
    return false;
  }
}

// Que debe verse. La aplicacion interna es "app" y solo "app"; un usuario de Firebase rechazado ve "login".
export function authView(state: AuthState): AuthView {
  if (!state.initialized) {
    return "loading";
  }

  if (!state.hasFirebaseUser) {
    return "login";
  }

  switch (state.bootstrap) {
    case "authorized":
      return "app";
    case "denied":
    case "password":
      return "login";
    case "error":
      return "error";
    default:
      return "loading";
  }
}

// /login solo envia a "/" a quien YA esta autorizado. Estar autenticado por Firebase no basta: un usuario rechazado debe poder ver el
// mensaje en /login sin rebotar a "/" (que lo devolveria a /login). `deniedByServer`: el servidor ya lo rechazo (?acceso=denegado).
export function shouldLeaveLogin(state: AuthState, deniedByServer = false): boolean {
  return authView(state) === "app" && !deniedByServer;
}
