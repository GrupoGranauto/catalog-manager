// Accion asincrona con espera: una sola solicitud activa a la vez y un resultado explicito. Modulo puro (sin React) para probarlo con `npm test`.
//
// Regla global de UX: toda accion que haga esperar a la persona muestra un indicador de carga REAL (el estado lo decide la solicitud en curso, sin temporizadores) y ignora los envios
// repetidos mientras dura. Este modulo es la parte logica; la visual es LoadingButton / LoadingOverlay / ConfirmDialog (`loading`).

export const MSG_UNEXPECTED_ERROR = "Ocurrió un error inesperado";

export interface ActionGuard {
  // Hay una solicitud en curso.
  readonly busy: boolean;
  // Intenta tomar el turno: false si ya hay una solicitud activa (el envio repetido se ignora).
  tryStart: () => boolean;
  // Libera el turno. Siempre se llama al terminar, con exito o con error.
  finish: () => void;
}

export function createActionGuard(): ActionGuard {
  let busy = false;

  return {
    get busy() {
      return busy;
    },
    tryStart() {
      if (busy) {
        return false;
      }

      busy = true;

      return true;
    },
    finish() {
      busy = false;
    },
  };
}

export type GuardedOutcome<T> =
  // Ya habia una solicitud activa: no se envio otra.
  | { status: "ignored" }
  | { status: "done"; value: T }
  // La accion lanzo una excepcion (red, 4xx/5xx convertido en Error, tiempo agotado...). El turno ya quedo libre.
  | { status: "failed"; error: unknown };

// Ejecuta `action` si el turno esta libre. El turno se libera SIEMPRE (finally): un 400, 401, 403, 404, 409, 500, un fallo de red o un tiempo agotado nunca dejan un boton, un overlay o
// una pantalla bloqueados para siempre.
export async function runGuarded<T>(guard: ActionGuard, action: () => Promise<T>): Promise<GuardedOutcome<T>> {
  if (!guard.tryStart()) {
    return { status: "ignored" };
  }

  try {
    return { status: "done", value: await action() };
  } catch (error) {
    return { status: "failed", error };
  } finally {
    guard.finish();
  }
}

// Mensaje legible de un error: el del Error si lo trae; si no, el de respaldo.
export function errorMessage(error: unknown, fallback: string = MSG_UNEXPECTED_ERROR): string {
  return error instanceof Error && error.message ? error.message : fallback;
}
