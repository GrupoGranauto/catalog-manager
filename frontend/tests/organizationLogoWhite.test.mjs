// Version blanca del logo sobre el menu lateral (`npm test`): regla pura de transparencia y comprobaciones de los componentes. El archivo nunca se modifica.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { SAMPLE_SIZE, isFigureOnTransparency, isShadedFigure, logoNeedsWhiteVersion } from "../src/lib/logoTransparency.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

// Imagen sintetica de 100x100: alfa 255 donde `visible(x, y)`, y `outside` en el resto.
function pixels(visible, size = 100, outside = 0) {
  const data = new Uint8ClampedArray(size * size * 4);

  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      data[(y * size + x) * 4 + 3] = visible(x, y) ? 255 : outside;
    }
  }

  return data;
}

const letters = (x, y) => y >= 30 && y < 70 && x >= 10 && x < 90 && x % 20 < 8;
const circle = (x, y) => (x - 49.5) ** 2 + (y - 49.5) ** 2 <= 50 ** 2;
const roundedRect = (x, y) => x >= 5 && x < 95 && y >= 20 && y < 80 && !((x < 10 || x >= 90) && (y < 25 || y >= 75));

test("figura sobre fondo transparente: version blanca", () => {
  assert.equal(isFigureOnTransparency(pixels(letters), 100, 100), true);
});

test("sin transparencia (JPG, PNG opaco o con fondo blanco): tal cual, nunca un cuadro blanco", () => {
  assert.equal(isFigureOnTransparency(pixels(() => true), 100, 100), false);
});

test("bloque macizo con margen o esquinas transparentes: tal cual", () => {
  for (const shape of [circle, roundedRect, (x, y) => x >= 20 && x < 80 && y >= 20 && y < 80]) {
    assert.equal(isFigureOnTransparency(pixels(shape), 100, 100), false);
  }
});

test("imagen vacia o solo sombras tenues: tal cual", () => {
  assert.equal(isFigureOnTransparency(pixels(() => false), 100, 100), false);
  assert.equal(isFigureOnTransparency(pixels(() => false, 100, 100), 100, 100), false);
});

// Canvas falso: solo lo que usa la lectura de pixeles.
function canvasWith(shape, seen = {}) {
  return () => ({
    getContext: () => ({
      drawImage: (_image, _x, _y, width, height) => Object.assign(seen, { width, height }),
      getImageData: (_x, _y, width) => ({ data: pixels(shape, width) }),
    }),
  });
}

test("se analiza una muestra reducida de la imagen cargada", () => {
  const seen = {};

  assert.equal(logoNeedsWhiteVersion({ naturalWidth: 1000, naturalHeight: 1000 }, canvasWith((x, y) => x % 20 < 5 && y > 10, seen)), true);
  assert.deepEqual(seen, { width: SAMPLE_SIZE, height: SAMPLE_SIZE });
});

test("si la imagen no se puede leer se muestra tal cual", () => {
  const image = { naturalWidth: 10, naturalHeight: 10 };

  assert.equal(logoNeedsWhiteVersion(image, () => ({ getContext: () => null })), false);
  assert.equal(
    logoNeedsWhiteVersion(image, () => {
      throw new Error("sin canvas");
    }),
    false,
  );
});

test("la version blanca es solo un filtro CSS (menu lateral y, en tema oscuro, tarjetas y vistas previas), sin generar ni subir otra imagen", () => {
  const surface = source("components/ui/OrganizationLogoSurface.tsx");
  const lib = source("lib/logoTransparency.ts");

  assert.match(surface, /const onDarkMenu = variant === "sidebar" \|\| variant === "menu-preview";/);
  assert.match(surface, /const flatWhite = onDarkMenu \? "brightness-0 invert" : "dark:brightness-0 dark:invert";/);
  assert.match(surface, /const filter = whiteSrc !== src \? "" : ` \$\{shadedSrc === src \? tonalWhite : flatWhite\}`;/);
  assert.doesNotMatch(lib, /toDataURL|toBlob|putImageData|fetch|localStorage/);
});

test("la administracion previsualiza el logo sobre el menu lateral sin controles nuevos", () => {
  const manager = source("components/OrganizationLogoManager.tsx");

  assert.match(manager, /bg-sidebar-gradient[\s\S]*?<OrganizationLogoSurface[\s\S]*?variant="menu-preview"/);
  assert.equal(manager.match(/<input\b/g).length, 1);
  assert.equal(manager.match(/<button\b/g).length, 2);
  assert.equal(manager.match(/<LoadingButton\b/g).length, 1);
});

test("sombreados o varios tonos: la version blanca los conserva; un tono plano sigue en blanco plano", () => {
  const painted = (color) => {
    const data = pixels(letters);

    for (let index = 0; index < data.length; index += 4) {
      data.set(color((index / 4) % 100), index);
    }

    return data;
  };
  const shaded = (color) => isShadedFigure(painted(color), 100, 100);

  assert.equal(shaded((x) => [150 + x, 70 + x, 20]), true);                              // degradado naranja
  assert.equal(shaded((x) => (x < 50 ? [240, 130, 30] : [50, 50, 50])), true);
  assert.equal(shaded(() => [30, 30, 30]), false);
  assert.equal(shaded(() => [240, 130, 30]), false);
  assert.equal(isShadedFigure(pixels(() => true), 100, 100), false);                     // sin transparencia se deja con sus colores
});
