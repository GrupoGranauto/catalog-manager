// Ultimo filtro usado por persona, organizacion y catalogo: copia en este navegador y en el servidor (para recuperarlo en otro equipo). Se conserva mientras no pase
// una hora sin usar el catalogo; despues se aplican los predeterminados. Solo guarda la vista (busqueda, filtros y estado), nunca filas. Es una preferencia: si algo
// falla, todo funciona igual.
import type { ViewDefinition } from "./savedFilters";

export const LAST_VIEW_TTL_MS = 60 * 60 * 1000;
export const LAST_VIEW_BEAT_MS = 60 * 1000;
// Al servidor: poco despues de cada cambio y, sin cambios, cada pocos minutos con la pestana visible.
export const LAST_VIEW_SYNC_MS = 3 * 1000;
export const LAST_VIEW_SERVER_BEAT_MS = 5 * 60 * 1000;
const PREFIX = "cm.lastView.v1";

type Storage = Pick<globalThis.Storage, "getItem" | "setItem" | "removeItem">;

export function lastViewKey(userId: string, organizationId: string, catalogId: string): string {
  return [PREFIX, userId, organizationId, catalogId].map(encodeURIComponent).join(":");
}

// La vista es de quien abrio el catalogo. Si la sesion de Firebase ya es de otra cuenta (cambio de cuenta en otra ventana del mismo navegador), no se envia al
// servidor: quedaria guardada como filtro de esa otra persona.
export function ownsSession(ownerUid: string | null, currentUid: string | null | undefined): boolean {
  return ownerUid !== null && ownerUid === currentUid;
}

export function browserStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

export function writeLastView(storage: Storage | null, key: string, definition: ViewDefinition, now = Date.now()): void {
  try {
    storage?.setItem(key, JSON.stringify({ usedAt: now, definition }));
  } catch {
    // sin espacio o bloqueado: solo se pierde recordar la vista
  }
}

export function clearLastView(storage: Storage | null, key: string): void {
  try {
    storage?.removeItem(key);
  } catch {
    // igual que arriba
  }
}

export type LastView = { state: "fresh"; definition: ViewDefinition; usedAt: number } | { state: "expired" | "none" };

export interface ServerView {
  available: boolean;
  state: "fresh" | "expired" | "none";
  definition: ViewDefinition | null;
  age_seconds: number | null;
}

// El servidor solo recibe la vista si CONFIRMO que puede guardarla (`available`): sin su tabla de metadata (Usuarios sin migrar) no se envia nada, en vez de provocar un 503 en cada cambio.
// Una lectura fallida (sin red, error) tampoco autoriza el envio. Los errores de una escritura real no se ocultan.
export function serverAcceptsView(server: ServerView | null): boolean {
  return server?.available === true;
}

// Gana la vista usada mas recientemente. La antiguedad del servidor la calcula el servidor: no depende del reloj de otro equipo.
export function pickLastView(local: LastView, server: ServerView | null, now = Date.now()): LastView {
  const remote: LastView | null =
    server?.available && server.state === "fresh" && server.definition && typeof server.age_seconds === "number"
      ? { state: "fresh", definition: server.definition, usedAt: now - server.age_seconds * 1000 }
      : null;

  if (remote?.state === "fresh") {
    return local.state === "fresh" && local.usedAt >= remote.usedAt ? local : remote;
  }

  if (local.state === "fresh") {
    return local;
  }

  return { state: local.state === "expired" || (server?.available && server.state === "expired") ? "expired" : "none" };
}

// "fresh": hay vista vigente. "expired": paso mas de una hora (se borra). "none": no habia nada utilizable.
export function readLastView(storage: Storage | null, key: string, now = Date.now()): LastView {
  try {
    const raw = storage?.getItem(key);

    if (!raw) {
      return { state: "none" };
    }

    const value = JSON.parse(raw) as { usedAt?: unknown; definition?: ViewDefinition };

    if (typeof value.usedAt !== "number" || !value.definition || typeof value.definition !== "object") {
      return { state: "none" };
    }

    if (now - value.usedAt > LAST_VIEW_TTL_MS) {
      storage?.removeItem(key);

      return { state: "expired" };
    }

    return { state: "fresh", definition: value.definition, usedAt: value.usedAt };
  } catch {
    return { state: "none" };
  }
}
