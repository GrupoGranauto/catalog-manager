// Decisiones de teclado y activación del menú de fila (`RowActionsMenu`). Módulo puro: sin React ni DOM, para probarlo con `npm test`.

export type TriggerClickIntent = "dismiss" | "open" | "open-focus-first";

// `detail` es el del evento `click`: 0 cuando no lo produjo el puntero (Enter, Espacio o tecnología de asistencia). En ese caso el foco entra al menú; con el puntero se queda en el disparador.
export function triggerClickIntent(open: boolean, detail: number): TriggerClickIntent {
  if (open) {
    return "dismiss";
  }

  return detail === 0 ? "open-focus-first" : "open";
}

const isActivationKey = (key: string) => key === "Enter" || key === " ";

// `ignore-repeat`: tecla de activación mantenida pulsada. Hay que anular su efecto: el foco cambia de elemento al abrir o al elegir, y la repetición activaría el nuevo (p. ej. una acción del menú).
export type TriggerKeyIntent = "open-first" | "open-last" | "dismiss" | "leave" | "ignore-repeat" | null;

export function triggerKeyIntent(key: string, { open, repeat }: { open: boolean; repeat: boolean }): TriggerKeyIntent {
  if (isActivationKey(key)) {
    // Sin repetición no se intercepta: el navegador lo convierte en `click` (ver `triggerClickIntent`).
    return repeat ? "ignore-repeat" : null;
  }

  if (key === "ArrowDown") {
    return "open-first";
  }

  if (key === "ArrowUp") {
    return "open-last";
  }

  if (!open) {
    return null;
  }

  if (key === "Escape") {
    return "dismiss";
  }

  // Tab y Shift+Tab: se cierra sin anular la tecla, para que la navegación siga su orden natural.
  return key === "Tab" ? "leave" : null;
}

export type PanelKeyIntent = "next" | "previous" | "first" | "last" | "dismiss" | "leave" | "ignore-repeat" | null;

export function panelKeyIntent(key: string, { repeat }: { repeat: boolean }): PanelKeyIntent {
  if (isActivationKey(key)) {
    return repeat ? "ignore-repeat" : null;
  }

  switch (key) {
    case "ArrowDown":
      return "next";
    case "ArrowUp":
      return "previous";
    case "Home":
      return "first";
    case "End":
      return "last";
    case "Escape":
      return "dismiss";
    case "Tab":
      return "leave";
    default:
      return null;
  }
}
