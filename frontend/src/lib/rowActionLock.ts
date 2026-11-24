import { useSyncExternalStore } from "react";

// Exclusión mutua de las acciones MUTANTES de fila dentro de este contexto de ejecución del frontend (una pestaña). La tarjeta móvil y la tabla conviven en el DOM: cada una tiene sus propias
// guardas (`useGuardedAction`/`useSubmitGuard`), así que dos activaciones en el mismo tick podían iniciar dos peticiones antes de que el estado de React llegara a la otra variante. Aquí el turno
// se toma de forma SÍNCRONA, antes de la petición y sin depender de renders, efectos ni `disabled`; el estado visual solo lo REFLEJA. Complementa (no sustituye) las guardas de cada instancia.
//
// Límites: NO protege contra otras pestañas, otros navegadores, otros usuarios ni llamadas directas a la API (eso es del backend). Sin temporizadores ni persistencia: el turno se libera solo
// cuando la operación termina (éxito, error o excepción), aunque la fila que la inició ya no esté montada.

// La clave identifica la ENTIDAD que se muta; las operaciones incompatibles sobre la misma entidad la comparten. `catalogo_id`, `registro_id` y `campo_id` son UUID del backend (el catálogo ya
// determina la organización).
// Catálogo: eliminar (desactivar), reactivar, solicitar borrado, aprobar y rechazar.
export const catalogLockKey = (catalogId: string) => `catalog:${catalogId}`;
// Registro: dar de baja, reactivar y eliminar.
export const recordLockKey = (catalogId: string, registroId: string) => `record:${catalogId}:${registroId}`;
// Campo: eliminar.
export const fieldLockKey = (catalogId: string, campoId: string) => `field:${catalogId}:${campoId}`;

interface Holder {
  // Texto de progreso de las operaciones SIN diálogo (para que una instancia montada después lo muestre); null si el progreso vive en un diálogo.
  progress: string | null;
}

const holders = new Map<string, Holder>();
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

// Toma el turno. Devuelve la función que lo libera, o null si ya hay una operación en curso sobre esa entidad. La función de liberación pertenece a ESTE turno (su propietario): llamarla dos
// veces, o después de que otro haya tomado la misma clave, no hace nada.
export function tryAcquireRowLock(key: string, progress: string | null = null): (() => void) | null {
  if (holders.has(key)) {
    return null;
  }

  const holder: Holder = { progress };

  holders.set(key, holder);
  emit();

  return () => {
    if (holders.get(key) === holder) {
      holders.delete(key);
      emit();
    }
  };
}

// Ejecuta `task` en exclusiva. El turno se toma antes de llamar a `task` (todo en el mismo tick) y se libera SIEMPRE al terminar. Si la entidad está ocupada no se llama a `task` (sin reintentos
// ni cola) y devuelve false. Las excepciones se propagan después de liberar.
export async function runWithRowLock(key: string, progress: string | null, task: () => Promise<unknown>): Promise<boolean> {
  const release = tryAcquireRowLock(key, progress);

  if (!release) {
    return false;
  }

  try {
    await task();
  } finally {
    release();
  }

  return true;
}

export function isRowLocked(key: string): boolean {
  return holders.has(key);
}

export function rowLockProgress(key: string): string | null {
  return holders.get(key)?.progress ?? null;
}

export function activeRowLockCount(): number {
  return holders.size;
}

// Reflejo visual del turno (deshabilitar la acción y, si aplica, mostrar el progreso) en cualquier instancia, incluida una montada después de iniciar la operación.
export function useRowLocked(key: string): boolean {
  return useSyncExternalStore(
    subscribe,
    () => isRowLocked(key),
    () => false
  );
}

export function useRowLockProgress(key: string | undefined): string | null {
  return useSyncExternalStore(
    subscribe,
    () => (key ? rowLockProgress(key) : null),
    () => null
  );
}
