// Loader institucional de Auto Insights: geometria y constantes. Modulo puro (sin React) para probarlo con `npm test`.
//
// La geometria es la del isotipo oficial (seis teselas con esquinas redondeadas sobre una rejilla inclinada). En public/brand solo existen PNG del isotipo, que no permiten animar
// teselas por separado: por eso el loader dibuja el mismo isotipo en SVG, con las mismas posiciones, tamano, radio e inclinacion. No es una aproximacion del logotipo.

export type LoaderSize = "sm" | "md" | "lg";

export const LOADER_TILE_SIZE = 100;
export const LOADER_TILE_RADIUS = 26;
export const LOADER_GROUP_TRANSFORM = "translate(60, 40) skewX(-20)";

// El viewBox recorta al contenido real del isotipo: con la inclinacion, la ultima tesela cae a la izquierda de x = 0 y un viewBox "0 0 500 500" la cortaria.
export const LOADER_VIEWBOX = "-80 70 500 400";

export const LOADER_TILES = [
  { x: 20, y: 40 },
  { x: 210, y: 40 },
  { x: 115, y: 135 },
  { x: 305, y: 135 },
  { x: 210, y: 230 },
  { x: 20, y: 325 },
] as const;

// Las teselas se encienden una tras otra (orden de lectura). El ciclo completo dura lo mismo que `ai-loader-tile` en globals.css.
export const LOADER_STEP_MS = 120;
export const LOADER_CYCLE_MS = 1800;

export const LOADER_DEFAULT_LABEL = "Cargando...";

export const LOADER_SIZE_CLASS: Record<LoaderSize, string> = {
  sm: "h-4 w-4",
  md: "h-8 w-8",
  lg: "h-14 w-14",
};

export function tileDelay(index: number): string {
  return `${index * LOADER_STEP_MS}ms`;
}

// Texto que lee un lector de pantalla: la etiqueta si hay, y si no el texto por defecto (el indicador nunca queda mudo).
export function loaderAnnouncement(label?: string | null): string {
  const text = typeof label === "string" ? label.trim() : "";

  return text === "" ? LOADER_DEFAULT_LABEL : text;
}
