// Cambios sin guardar (D1). Modulo puro (sin React) para probarlo con `npm test`; el hook vive en useUnsavedChanges.ts.

export const MSG_UNSAVED_TITLE = "Tienes cambios sin guardar";
export const MSG_UNSAVED_BODY = "Si sales ahora, se perderá lo que capturaste.";
export const LABEL_UNSAVED_LEAVE = "Salir sin guardar";
export const LABEL_UNSAVED_STAY = "Seguir editando";

// Formularios abiertos, del mas antiguo al mas reciente. Un cierre que no pertenece al formulario (la X de un dialogo, cerrar sesion) pregunta aqui antes de salir.
export interface LeaveGuard {
  // Hay algo que perder o una operacion en curso.
  active: () => boolean;
  request: (action: () => void) => void;
}

const guards: LeaveGuard[] = [];

export function registerLeaveGuard(guard: LeaveGuard): () => void {
  guards.push(guard);

  return () => {
    const index = guards.indexOf(guard);

    if (index >= 0) {
      guards.splice(index, 1);
    }
  };
}

// Ejecuta `action` si no hay nada que perder; si lo hay, decide el formulario mas reciente (pregunta, o no hace nada mientras guarda).
export function requestLeave(action: () => void): void {
  const guard = [...guards].reverse().find((item) => item.active());

  if (guard) {
    guard.request(action);
  } else {
    action();
  }
}

// Contenido actual de un formulario: sirve para saber si cambio respecto de como se abrio (volver al valor original deja de contar como cambio).
export function snapshotOf(entries: Iterable<[string, unknown]>): string {
  return JSON.stringify(
    [...entries].map(([name, value]) => {
      const file = value as { name?: string; size?: number; lastModified?: number } | null;

      return [name, typeof value === "string" ? value : file && file.size ? `${file.name}:${file.size}:${file.lastModified}` : ""];
    })
  );
}

// Un enlace a la misma pagina (p. ej. un ancla) no saca del formulario.
export function leavesPage(href: string, current: { href: string; origin: string; pathname: string; search: string }): boolean {
  try {
    const target = new URL(href, current.href);

    return /^https?:$/.test(target.protocol) && (target.origin !== current.origin || target.pathname !== current.pathname || target.search !== current.search);
  } catch {
    return false;
  }
}
