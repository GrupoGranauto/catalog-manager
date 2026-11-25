import { useSyncExternalStore } from "react";

import { setRowActionFeedback } from "@/lib/rowActionFeedback";
import { catalogLockKey, tryAcquireRowLock } from "@/lib/rowActionLock";

// «Reactivar catálogo» protege la operación COMPLETA, no solo la petición: tras el 2xx la lista de «Catálogos inactivos» todavía se está recargando y `router.refresh()` no devuelve una promesa que
// diga cuándo (ni si) llegó. Por eso el turno síncrono del catálogo (`lib/rowActionLock`, el mismo de desactivar, solicitar, aprobar y rechazar) NO se libera con la respuesta: queda RETENIDO hasta
// que haya EVIDENCIA de que la lista se actualizó:
//   1. no queda ninguna instancia montada del botón (la fila salió de la lista, la pantalla cambió o el usuario navegó: lo siguiente que se monte viene de una lectura nueva), o
//   2. llega una versión nueva de la fila que SIGUE en la lista (`listVersion`): el servidor volvió a leerla después de otro cambio (p. ej. se desactivó otra vez, más tarde).
// No hay marcas permanentes ni temporizadores. Mientras tanto el botón de reactivar no existe en ninguna variante: solo se ofrece «Actualizar lista», que únicamente LEE.
// El turno lo libera este módulo, que es quien lo retiene (la función de liberación del propietario). El error se comparte por catálogo con el almacén de retroalimentación ya existente.

export const REACTIVATING = "Reactivando...";

export const reactivationFeedbackKey = (catalogId: string) => `reactivate-catalog:${catalogId}`;

interface Hold {
  version: string;
  release: () => void;
}

const holds = new Map<string, Hold>();
const mounted = new Map<string, number>();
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

function setError(catalogId: string, error: string | null): void {
  setRowActionFeedback(reactivationFeedbackKey(catalogId), { pending: null, error });
}

function settle(catalogId: string): void {
  const hold = holds.get(catalogId);

  if (!hold) {
    return;
  }

  holds.delete(catalogId);
  hold.release();
  emit();
}

// Cada instancia del botón (tarjeta, tabla) se registra al montarse. La comprobación de «no queda ninguna» se hace en una microtarea: un desmontaje y montaje en el mismo commit de React no cuenta.
export function mountReactivationInstance(catalogId: string): () => void {
  mounted.set(catalogId, (mounted.get(catalogId) ?? 0) + 1);

  let active = true;

  return () => {
    if (!active) {
      return;
    }

    active = false;
    mounted.set(catalogId, (mounted.get(catalogId) ?? 1) - 1);

    queueMicrotask(() => {
      if (mounted.get(catalogId) === 0) {
        mounted.delete(catalogId);
        // Libera SOLO un turno retenido tras un éxito. Una petición todavía en vuelo no está retenida aquí: su turno lo libera ella al terminar.
        settle(catalogId);
        setError(catalogId, null);
      }
    });
  };
}

// La fila sigue en la lista con otra versión: es una lectura posterior del servidor, así que el estado retenido ya no aplica.
export function confirmListVersion(catalogId: string, version: string): void {
  const hold = holds.get(catalogId);

  if (hold && hold.version !== version) {
    settle(catalogId);
  }
}

export type ReactivationSend = { status: "confirmed" } | { status: "failed"; message: string } | { status: "ignored" };

export type ReactivationOutcome = "locked" | "confirmed" | "failed" | "ignored";

interface RunCatalogReactivation {
  catalogId: string;
  listVersion: string;
  // La petición real: `confirmed` SOLO con respuesta correcta del backend. Un error de red es resultado incierto y se trata como fallo (sin reintentos automáticos).
  send: () => Promise<ReactivationSend>;
  // Pide la lectura nueva de la lista (solo lectura). Un fallo de esa lectura no convierte la reactivación en fallida.
  onConfirmed: () => void;
}

export async function runCatalogReactivation({ catalogId, listVersion, send, onConfirmed }: RunCatalogReactivation): Promise<ReactivationOutcome> {
  const release = tryAcquireRowLock(catalogLockKey(catalogId), REACTIVATING);

  if (!release) {
    return "locked";
  }

  let held = false;

  try {
    setError(catalogId, null);

    const result = await send();

    if (result.status === "failed") {
      // Sin ninguna instancia montada no se guarda un aviso que nadie va a ver (quedaría obsoleto).
      if (mounted.get(catalogId)) {
        setError(catalogId, result.message);
      }

      return "failed";
    }

    if (result.status === "ignored") {
      return "ignored";
    }

    if (mounted.get(catalogId)) {
      holds.set(catalogId, { version: listVersion, release });
      held = true;
      emit();
    }

    onConfirmed();

    return "confirmed";
  } finally {
    if (!held) {
      release();
    }
  }
}

export function isAwaitingList(catalogId: string): boolean {
  return holds.has(catalogId);
}

export function activeHoldCount(): number {
  return holds.size;
}

export function useAwaitingList(catalogId: string): boolean {
  return useSyncExternalStore(
    subscribe,
    () => isAwaitingList(catalogId),
    () => false
  );
}
