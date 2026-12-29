// Aprobaciones de borrado definitivo sin dejar la ventana esperando. La peticion sigue en el navegador y la fila muestra «Eliminando…».
// Se envian UNA A LA VEZ (como cuando habia que esperar cada ventana): varios borrados simultaneos cambiarian las mismas tablas. Lo que aun no se ha enviado se pierde si se cierra
// la pestana (la solicitud queda pendiente), por eso el navegador pregunta antes de salir mientras haya alguno en curso. Sin persistencia ni temporizadores.
import { setRowActionFeedback } from "@/lib/rowActionFeedback";

export const DELETING_LABEL = "Eliminando…";

export type DeletionKind = "catalog" | "user";

export const deletionKey = (kind: DeletionKind, id: string) => `deletion-approval:${kind}:${id}`;

let tail: Promise<unknown> = Promise.resolve();
let unfinished = 0;

function warnOnLeave(event: BeforeUnloadEvent): void {
  event.preventDefault();
}

// Marca la fila, espera su turno y ejecuta `task`. La marca queda puesta: quien llama la retira con `releaseDeletion` si la entidad sigue existiendo (error o falta confirmar).
export function enqueueDeletion<T>(key: string, task: () => Promise<T>): Promise<T> {
  setRowActionFeedback(key, { pending: DELETING_LABEL, error: null });

  if (unfinished === 0 && typeof window !== "undefined") {
    window.addEventListener("beforeunload", warnOnLeave);
  }

  unfinished += 1;

  const result = tail.then(task).finally(() => {
    unfinished -= 1;

    if (unfinished === 0 && typeof window !== "undefined") {
      window.removeEventListener("beforeunload", warnOnLeave);
    }
  });

  tail = result.catch(() => undefined);      // un fallo no detiene a los siguientes

  return result;
}

export function releaseDeletion(key: string, error: string | null = null): void {
  setRowActionFeedback(key, { pending: null, error });
}
