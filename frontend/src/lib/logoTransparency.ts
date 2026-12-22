// Version blanca del logo de una organizacion sobre el menu lateral oscuro (docs/logos-organizacion.md). Modulo puro (sin React) para probarlo con `npm test`.
//
// Solo se LEEN los pixeles para decidir como dibujarlo: el archivo no se modifica, no se genera una imagen nueva y no se quita ningun fondo. La version blanca es un filtro CSS.
// Regla: se dibuja en blanco solo si el logo es una figura sobre fondo transparente. Sin transparencia, o si lo visible es un bloque casi macizo (rectangulo, esquinas
// redondeadas, circulo), el filtro lo convertiria en una mancha blanca: se deja con sus colores.

// Fraccion del rectangulo que encierra lo visible a partir de la cual se considera un bloque macizo (un circulo cubre pi/4 = 0.785).
export const MAX_SOLID_COVERAGE = 0.75;

// Un pixel cuenta como visible con al menos media opacidad (las sombras suaves y el suavizado de bordes no cuentan).
const VISIBLE_ALPHA = 128;

// Lado mayor de la muestra que se analiza.
export const SAMPLE_SIZE = 200;

export function isFigureOnTransparency(rgba: ArrayLike<number>, width: number, height: number): boolean {
  let visible = 0;
  let left = width;
  let right = -1;
  let top = height;
  let bottom = -1;

  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      if (rgba[(y * width + x) * 4 + 3] >= VISIBLE_ALPHA) {
        visible += 1;
        left = Math.min(left, x);
        right = Math.max(right, x);
        top = Math.min(top, y);
        bottom = Math.max(bottom, y);
      }
    }
  }

  return visible > 0 && visible / ((right - left + 1) * (bottom - top + 1)) <= MAX_SOLID_COVERAGE;
}

// Analiza una imagen ya cargada (URL de objeto, mismo origen). Si no se puede leer, false: el logo se muestra tal cual.
export function logoNeedsWhiteVersion(
  image: HTMLImageElement,
  createCanvas: () => HTMLCanvasElement = () => document.createElement("canvas"),
): boolean {
  try {
    const scale = Math.min(1, SAMPLE_SIZE / Math.max(image.naturalWidth, image.naturalHeight));
    const width = Math.max(1, Math.round(image.naturalWidth * scale));
    const height = Math.max(1, Math.round(image.naturalHeight * scale));
    const canvas = createCanvas();

    canvas.width = width;
    canvas.height = height;

    const context = canvas.getContext("2d", { willReadFrequently: true });

    if (!context) {
      return false;
    }

    context.drawImage(image, 0, 0, width, height);

    return isFigureOnTransparency(context.getImageData(0, 0, width, height).data, width, height);
  } catch {
    return false;
  }
}
