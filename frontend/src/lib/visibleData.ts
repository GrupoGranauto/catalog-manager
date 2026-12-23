import { useSyncExternalStore } from "react";

// OPS-04: con filtro, busqueda o pagina 2+ la tabla vuelve a pedir sus datos DESPUES de que llega la lectura del servidor. Mientras las filas visibles sean anteriores a un cambio, ninguna accion de
// fila se vuelve a ofrecer. La tabla publica el estado; las acciones esperan dentro de su turno. Si la nueva lectura falla (tras un reintento), la espera termina (el dialogo no queda colgado) pero las
// filas siguen marcadas como atrasadas hasta que una lectura posterior (cambiar pagina, filtro o busqueda) funcione.
// Limite de CADA lectura posterior a un cambio: la recarga del servidor, la lectura de la tabla y su unico reintento. Nunca limita ni repite la escritura.
export const RELOAD_TIMEOUT_MS = 20000;

// `true` si `promise` termina dentro del limite; `false` si no. Una respuesta tardia se ignora.
export function settledWithin(promise: Promise<unknown>, limit = RELOAD_TIMEOUT_MS): Promise<boolean> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), limit);
    const done = () => {
      clearTimeout(timer);
      resolve(true);
    };

    promise.then(done, done);
  });
}

interface TableState {
  waiting: (() => void)[];
}

const stale = new Map<string, TableState>();
const listeners = new Set<() => void>();

function emit(): void {
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);

  return () => {
    listeners.delete(listener);
  };
}

function settle(state: TableState): void {
  state.waiting.splice(0).forEach((resolve) => resolve());
}

// Las filas visibles quedaron atrasadas: se esta pidiendo la vista actual.
export function markVisibleDataPending(catalogId: string): void {
  if (!stale.has(catalogId)) {
    stale.set(catalogId, { waiting: [] });
    emit();
  }
}

// Las filas visibles ya son las nuevas (o la tabla se desmonto y ya no hay filas que ofrecer).
export function markVisibleDataFresh(catalogId: string): void {
  const state = stale.get(catalogId);

  if (state) {
    stale.delete(catalogId);
    settle(state);
    emit();
  }
}

// La lectura fallo: se libera la espera, pero las filas siguen atrasadas.
export function markVisibleDataFailed(catalogId: string): void {
  const state = stale.get(catalogId);

  if (state) {
    settle(state);
  }
}

export function whenVisibleDataSettled(catalogId: string): Promise<void> {
  const state = stale.get(catalogId);

  return state ? new Promise<void>((resolve) => state.waiting.push(resolve)) : Promise.resolve();
}

export function isVisibleDataStale(catalogId: string): boolean {
  return stale.has(catalogId);
}

export function useVisibleDataStale(catalogId: string): boolean {
  return useSyncExternalStore(
    subscribe,
    () => isVisibleDataStale(catalogId),
    () => false
  );
}
