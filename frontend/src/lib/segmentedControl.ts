// Navegacion por teclado de un control segmentado (grupo de radios con tabindex itinerante). Modulo puro (sin React) para probarlo con `npm test`.

export interface SegmentOptionState {
  disabled?: boolean;
}

export type SegmentKey = "ArrowRight" | "ArrowDown" | "ArrowLeft" | "ArrowUp" | "Home" | "End";

const FORWARD: readonly string[] = ["ArrowRight", "ArrowDown"];
const BACKWARD: readonly string[] = ["ArrowLeft", "ArrowUp"];

export function isSegmentKey(key: string): key is SegmentKey {
  return FORWARD.includes(key) || BACKWARD.includes(key) || key === "Home" || key === "End";
}

// Indice de la opcion a la que lleva la tecla, saltando las deshabilitadas y dando la vuelta en los extremos. null = la tecla no mueve nada (otra tecla, sin opciones habilitadas, o
// la unica habilitada ya es la actual).
export function nextSegmentIndex(options: readonly SegmentOptionState[], current: number, key: string): number | null {
  if (!isSegmentKey(key)) {
    return null;
  }

  const enabled = options.map((option, index) => (option.disabled ? -1 : index)).filter((index) => index >= 0);

  if (enabled.length === 0) {
    return null;
  }

  let target: number;

  if (key === "Home") {
    target = enabled[0];
  } else if (key === "End") {
    target = enabled[enabled.length - 1];
  } else {
    const step = FORWARD.includes(key) ? 1 : -1;
    const position = enabled.indexOf(current);

    if (position === -1) {
      // La opcion actual no esta entre las habilitadas (o no hay seleccion): hacia delante la primera habilitada, hacia atras la ultima.
      target = step === 1 ? enabled[0] : enabled[enabled.length - 1];
    } else {
      target = enabled[(position + step + enabled.length) % enabled.length];
    }
  }

  return target === current ? null : target;
}

// Indice que recibe el foco con Tab (tabindex itinerante): la opcion seleccionada si se puede usar; si no, la primera habilitada.
export function tabStopIndex(options: readonly SegmentOptionState[], selected: number): number {
  if (selected >= 0 && !options[selected]?.disabled) {
    return selected;
  }

  return options.findIndex((option) => !option.disabled);
}
