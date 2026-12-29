import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { isFigureOnTransparency, isLightFigure, logoNeedsWhiteVersion, logoTraits } from "../src/lib/logoTransparency.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

const SIZE = 40;

// Lienzo sintético: `paint(x, y)` devuelve [r, g, b, a] o null (transparente).
function pixels(paint) {
  const data = new Uint8ClampedArray(SIZE * SIZE * 4);

  for (let y = 0; y < SIZE; y += 1) {
    for (let x = 0; x < SIZE; x += 1) {
      const color = paint(x, y);

      if (color) data.set(color, (y * SIZE + x) * 4);
    }
  }

  return data;
}

const WHITE = [255, 255, 255, 255];
const LIGHT_GRAY = [220, 220, 220, 255];
const YELLOW = [255, 215, 0, 255];
const BLACK = [0, 0, 0, 255];
const RED = [195, 0, 47, 255];
const BLUE = [20, 60, 160, 255];

// Figura calada (franjas): no es un bloque macizo.
const stripes = (color) => (x) => (x % 4 < 2 ? color : null);

test("contraste: una figura clara sobre transparente pide fondo oscuro", () => {
  for (const color of [WHITE, LIGHT_GRAY, YELLOW]) {
    assert.equal(isLightFigure(pixels(stripes(color)), SIZE, SIZE), true, String(color));
  }
});

test("contraste: figuras oscuras o de color conservan la superficie clara", () => {
  for (const color of [BLACK, RED, BLUE]) {
    assert.equal(isFigureOnTransparency(pixels(stripes(color)), SIZE, SIZE), true);
    assert.equal(isLightFigure(pixels(stripes(color)), SIZE, SIZE), false, String(color));
  }
});

test("contraste: un logo opaco o un bloque macizo no cambia, aunque sea blanco", () => {
  assert.equal(isLightFigure(pixels(() => WHITE), SIZE, SIZE), false);
  assert.equal(isLightFigure(pixels((x, y) => ((x - 20) ** 2 + (y - 20) ** 2 <= 400 ? WHITE : null)), SIZE, SIZE), false);
});

test("contraste: en un logo mixto manda la parte mayoritaria; vacío no cambia", () => {
  const mostlyWhite = (x) => (x % 4 >= 2 ? null : x < 30 ? WHITE : RED);
  const mostlyDark = (x) => (x % 4 >= 2 ? null : x < 30 ? BLACK : WHITE);

  assert.equal(isLightFigure(pixels(mostlyWhite), SIZE, SIZE), true);
  assert.equal(isLightFigure(pixels(mostlyDark), SIZE, SIZE), false);
  assert.equal(isLightFigure(pixels(() => null), SIZE, SIZE), false);
});

test("contraste: logoTraits lee el lienzo una vez y ante un error no cambia nada", () => {
  let reads = 0;
  const data = pixels(stripes(WHITE));
  const image = { naturalWidth: SIZE, naturalHeight: SIZE };
  const canvas = () => ({ getContext: () => ({ drawImage() {}, getImageData: () => { reads += 1; return { data }; } }) });

  assert.deepEqual(logoTraits(image, canvas), { white: true, darkSurface: true, shaded: false });
  assert.equal(reads, 1);
  assert.equal(logoNeedsWhiteVersion(image, canvas), true);
  assert.deepEqual(logoTraits(image, () => { throw new Error("sin lienzo"); }), { white: false, darkSurface: false, shaded: false });
});

test("contraste: cambia solo el fondo de las superficies claras, nunca el menú lateral ni la imagen", () => {
  const surface = source("components/ui/OrganizationLogoSurface.tsx");

  assert.match(surface, /dark && SURFACES\[variant\] \? DARK_PALETTE_SURFACE : SURFACES\[variant\]/);
  assert.match(surface, /bg-sidebar-gradient dark:bg-primary-soft dark:bg-none/);
  assert.match(surface, /sidebar: "",\r?\n  "menu-preview": "",/);
});
