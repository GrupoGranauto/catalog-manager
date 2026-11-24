import { useEffect, useMemo, useSyncExternalStore } from "react";

// Retroalimentación (progreso y error) de las acciones de fila que viven dentro de un RowActionsMenu. El panel del menú está oculto al cerrarse, así que el mensaje NO puede dibujarse dentro de él:
// cada acción publica aquí su estado bajo una clave estable (acción + entidad) y `RowMenuFeedback` lo dibuja junto al disparador ⋮, fuera del panel. Como la clave es de la entidad (no de la
// instancia), la tarjeta móvil y la tabla —que conviven en el DOM— muestran el MISMO estado y no divergen al cambiar de viewport. No es un sistema global de notificaciones: solo estado en línea.

export interface RowActionFeedback {
  // Texto de la operación en curso («Reactivando…») o null.
  pending: string | null;
  // Mensaje de error ya seguro (el mismo que mostraba el componente) o null.
  error: string | null;
}

const EMPTY: RowActionFeedback = { pending: null, error: null };

const entries = new Map<string, RowActionFeedback>();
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

export function setRowActionFeedback(key: string, feedback: RowActionFeedback): void {
  if (!feedback.pending && !feedback.error) {
    if (entries.delete(key)) {
      emit();
    }

    return;
  }

  entries.set(key, { pending: feedback.pending, error: feedback.error });
  emit();
}

export function getRowActionFeedback(key: string): RowActionFeedback {
  return entries.get(key) ?? EMPTY;
}

export function useRowActionFeedback(key: string): RowActionFeedback {
  return useSyncExternalStore(
    subscribe,
    () => getRowActionFeedback(key),
    () => EMPTY
  );
}

// Publicador de UNA instancia: solo publica cuando el valor cambia respecto de lo que esta misma instancia ya publicó. Una instancia que nunca actuó (la variante oculta: tarjeta o tabla) no borra
// ni pisa el estado de la que sí ejecutó la acción. `dispose` retira el mensaje que esta instancia publicó (la fila desapareció tras recargar), nunca el de otra.
export function createRowFeedbackPublisher(key: string) {
  let published: RowActionFeedback = EMPTY;

  return {
    update(pending: string | null, error: string | null): void {
      if (published.pending === pending && published.error === error) {
        return;
      }

      published = { pending, error };
      setRowActionFeedback(key, published);
    },
    dispose(): void {
      if (published.pending || published.error) {
        setRowActionFeedback(key, EMPTY);
      }

      published = EMPTY;
    },
  };
}

// Hook de las acciones: publica el estado de la instancia que EJECUTA la acción y devuelve el estado compartido (la variante hermana también bloquea la acción mientras hay una operación en curso).
export function usePublishRowActionFeedback(
  key: string,
  enabled: boolean,
  pending: string | null,
  error: string | null
): RowActionFeedback {
  const publisher = useMemo(() => createRowFeedbackPublisher(key), [key]);
  const shared = useRowActionFeedback(key);

  useEffect(() => {
    if (enabled) {
      publisher.update(pending, error);
    }
  }, [enabled, publisher, pending, error]);

  useEffect(() => () => publisher.dispose(), [publisher]);

  return shared;
}
