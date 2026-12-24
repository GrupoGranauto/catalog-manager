// Cierre de sesion que nunca deja un rechazo sin atender. Desde Firebase 13.5 `signOut()` puede rechazar si el almacenamiento local del navegador esta bloqueado; en ese
// caso la sesion SIGUE abierta, asi que se reintenta una vez y, si vuelve a fallar, se avisa en pantalla. Modulo puro (sin imports) para probarlo con `npm test`.

export const SIGN_OUT_FAILED_EVENT = "catalog-manager:sign-out-failed";
export const SIGN_OUT_FAILED_MESSAGE = "No se pudo cerrar la sesión. Cierra las demás pestañas de Catalog Manager, recarga la página e inténtalo de nuevo.";

type Options = { retryDelayMs?: number; notify?: () => void };

function notifyWindow() {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(SIGN_OUT_FAILED_EVENT));
  }
}

/** true si la sesion quedo cerrada; false si no se pudo (ya avisado). */
export async function signOutSafely(signOut: () => Promise<void>, { retryDelayMs = 1000, notify = notifyWindow }: Options = {}): Promise<boolean> {
  try {
    await signOut();
    return true;
  } catch {
    await new Promise((resolve) => setTimeout(resolve, retryDelayMs));
  }

  try {
    await signOut();
    return true;
  } catch {
    notify();
    return false;
  }
}
