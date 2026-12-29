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

// Contraste en superficies claras (tarjeta, identidad y vista previa): un logo blanco o muy claro sobre transparente no se lee. En ese caso cambia SOLO el fondo (el del menu);
// la imagen y sus colores no se tocan. Luminancia relativa desde la que un pixel visible se considera claro y parte de lo visible que debe serlo.
export const LIGHT_LUMINANCE = 0.55;
export const MIN_LIGHT_SHARE = 0.6;

function channel(value: number): number {
  const c = value / 255;

  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

export function isLightFigure(rgba: ArrayLike<number>, width: number, height: number): boolean {
  if (!isFigureOnTransparency(rgba, width, height)) {
    return false;
  }

  let visible = 0;
  let light = 0;

  for (let index = 0; index < width * height * 4; index += 4) {
    if (rgba[index + 3] >= VISIBLE_ALPHA) {
      visible += 1;

      if (0.2126 * channel(rgba[index]) + 0.7152 * channel(rgba[index + 1]) + 0.0722 * channel(rgba[index + 2]) >= LIGHT_LUMINANCE) {
        light += 1;
      }
    }
  }

  return light / visible >= MIN_LIGHT_SHARE;
}

// Un logo con sombreados o varios tonos perdería su dibujo si se pintara de blanco plano: se muestra en tonos blancos (filtro CSS que conserva las diferencias de tono).
// Tiene tonos si al menos MIN_TONE_SHARE de lo visible se aparta más de TONE_DISTANCE (gris de 0 a 1) del tono más frecuente.
export const TONE_DISTANCE = 0.08;
export const MIN_TONE_SHARE = 0.1;

export function isShadedFigure(rgba: ArrayLike<number>, width: number, height: number): boolean {
  if (!isFigureOnTransparency(rgba, width, height)) {
    return false;
  }

  const tones = new Array<number>(256).fill(0);
  let visible = 0;

  for (let index = 0; index < width * height * 4; index += 4) {
    if (rgba[index + 3] >= VISIBLE_ALPHA) {
      tones[Math.round(0.2126 * rgba[index] + 0.7152 * rgba[index + 1] + 0.0722 * rgba[index + 2])] += 1;
      visible += 1;
    }
  }

  const main = tones.indexOf(Math.max(...tones));
  const apart = tones.reduce((total, count, tone) => total + (Math.abs(tone - main) > TONE_DISTANCE * 255 ? count : 0), 0);

  return visible > 0 && apart / visible >= MIN_TONE_SHARE;
}

export interface LogoTraits {
  // Figura sobre fondo transparente: admite la version blanca (menu lateral y tema oscuro).
  white: boolean;
  // Ademas es clara: en superficies claras necesita un fondo oscuro.
  darkSurface: boolean;
  // Con sombreados o varios tonos: la version blanca conserva las diferencias de tono.
  shaded: boolean;
}

// Analiza una imagen ya cargada (URL de objeto, mismo origen). Si no se puede leer, ambos false: el logo se muestra tal cual.
export function logoTraits(
  image: HTMLImageElement,
  createCanvas: () => HTMLCanvasElement = () => document.createElement("canvas"),
): LogoTraits {
  const none = { white: false, darkSurface: false, shaded: false };

  try {
    const scale = Math.min(1, SAMPLE_SIZE / Math.max(image.naturalWidth, image.naturalHeight));
    const width = Math.max(1, Math.round(image.naturalWidth * scale));
    const height = Math.max(1, Math.round(image.naturalHeight * scale));
    const canvas = createCanvas();

    canvas.width = width;
    canvas.height = height;

    const context = canvas.getContext("2d", { willReadFrequently: true });

    if (!context) {
      return none;
    }

    context.drawImage(image, 0, 0, width, height);

    const { data } = context.getImageData(0, 0, width, height);

    return { white: isFigureOnTransparency(data, width, height), darkSurface: isLightFigure(data, width, height), shaded: isShadedFigure(data, width, height) };
  } catch {
    return none;
  }
}

export function logoNeedsWhiteVersion(
  image: HTMLImageElement,
  createCanvas?: () => HTMLCanvasElement,
): boolean {
  return logoTraits(image, createCanvas).white;
}
