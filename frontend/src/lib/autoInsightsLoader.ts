// Loader institucional de Auto Insights: geometria y constantes. Modulo puro (sin React) para probarlo con `npm test`.
//
// Referencia oficial: public/brand/auto-insights-icon-purple.png (512 x 452). En public/brand solo existen PNG del isotipo, que no permiten animar los modulos por separado; por eso el loader
// reproduce el MISMO isotipo en SVG, exclusivamente para animar por piezas. La geometria no se dibuja a ojo: se midio sobre el PNG oficial y el ajuste se comprobo pixel a pixel contra el
// (IoU 0.97; la diferencia restante es un borde de ~1 px; la silueta ocupa el mismo recuadro que el PNG).
//
// Estructura del isotipo: seis modulos en una rejilla inclinada (pendiente 0.338, ~18.7 grados). Celdas (columna, fila): (0,0) (2,0) (1,1) (3,1) (2,2) (1,3); el hueco central es la celda (2,1).
// Cada modulo es un paralelogramo con las esquinas exteriores redondeadas (radio 11.65). Las esquinas donde dos modulos se tocan NO se redondean: asi la silueta queda unida como en el logo oficial.

export type LoaderSize = "sm" | "md" | "lg";

// Mismo lienzo que el PNG oficial: el isotipo queda completo, sin recorte y con ~2 unidades de margen.
export const LOADER_VIEWBOX = "0 0 512 452";
export const LOADER_VIEWBOX_WIDTH = 512;
export const LOADER_VIEWBOX_HEIGHT = 452;

export const LOADER_CORNER_RADIUS = 11.65;

// Pendiente de los bordes laterales (desplazamiento horizontal por unidad de alto). Todos los modulos comparten la misma inclinacion.
export const LOADER_SLANT = 0.338;

// Vertices (sup. izq., sup. der., inf. der., inf. izq.) de cada modulo SIN redondear, en orden de lectura (arriba-izquierda hacia abajo).
export const LOADER_MODULE_VERTICES = [
  [[35.9, 3.0], [168.6, 3.0], [130.3, 116.3], [-2.3, 116.3]],
  [[291.8, 3.0], [424.4, 3.0], [386.2, 116.3], [253.5, 116.3]],
  [[126.3, 114.2], [259.0, 114.2], [220.7, 227.4], [88.1, 227.4]],
  [[382.2, 114.2], [514.8, 114.2], [476.6, 227.4], [343.9, 227.4]],
  [[216.7, 225.4], [349.4, 225.4], [311.1, 338.6], [178.5, 338.6]],
  [[51.3, 336.5], [183.9, 336.5], [145.7, 449.8], [13.1, 449.8]],
] as const;

// Contorno de cada modulo: los mismos vertices con las esquinas exteriores redondeadas (arcos de radio LOADER_CORNER_RADIUS). Es lo que se dibuja.
export const LOADER_MODULE_PATHS = [
  "M33.2 10.9A11.65 11.65 0 0 1 44.3 3.0L152.4 3.0A11.65 11.65 0 0 1 163.4 18.4L130.3 116.3L13.9 116.3A11.65 11.65 0 0 1 2.9 100.9Z",
  "M289.1 10.9A11.65 11.65 0 0 1 300.2 3.0L408.2 3.0A11.65 11.65 0 0 1 419.2 18.4L386.2 116.3L253.5 116.3Z",
  "M126.3 114.2L259.0 114.2L220.7 227.4L104.3 227.4A11.65 11.65 0 0 1 93.3 212.0Z",
  "M382.2 114.2L498.6 114.2A11.65 11.65 0 0 1 509.6 129.6L479.3 219.5A11.65 11.65 0 0 1 468.2 227.4L343.9 227.4Z",
  "M216.7 225.4L349.4 225.4L313.8 330.7A11.65 11.65 0 0 1 302.7 338.6L178.5 338.6Z",
  "M48.6 344.4A11.65 11.65 0 0 1 59.7 336.5L183.9 336.5L148.4 441.9A11.65 11.65 0 0 1 137.3 449.8L29.3 449.8A11.65 11.65 0 0 1 18.3 434.4Z",
] as const;

// Los modulos se resaltan uno tras otro (orden de lectura); el resto queda visible con opacidad baja. El ciclo completo dura lo mismo que `ai-loader-tile` en globals.css.
export const LOADER_STEP_MS = 120;
export const LOADER_CYCLE_MS = 1800;

export const LOADER_DEFAULT_LABEL = "Cargando...";

export const LOADER_SIZE_CLASS: Record<LoaderSize, string> = {
  sm: "h-4 w-auto",
  md: "h-8 w-auto",
  lg: "h-14 w-auto",
};

// El ancho sale de la proporcion del isotipo (512 : 452); asi ningun tamano lo deforma ni lo recorta.
export const LOADER_ASPECT = LOADER_VIEWBOX_WIDTH / LOADER_VIEWBOX_HEIGHT;

// Fuente de verdad de los retrasos escalonados. NO se aplica en linea (la CSP descarta `style=`): globals.css los reproduce con `.ai-loader-tile:nth-child(n)` y una prueba verifica que coinciden.
export function moduleDelay(index: number): string {
  return `${index * LOADER_STEP_MS}ms`;
}

// Texto que lee un lector de pantalla: la etiqueta si hay, y si no el texto por defecto (el indicador nunca queda mudo).
export function loaderAnnouncement(label?: string | null): string {
  const text = typeof label === "string" ? label.trim() : "";

  return text === "" ? LOADER_DEFAULT_LABEL : text;
}
