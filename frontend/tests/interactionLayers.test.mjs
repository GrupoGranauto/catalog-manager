// M9: capa comun de tooltips y panel de exportacion como dialogo. Lectura del codigo, sin navegador.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const source = (file) => readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8");

test("la app monta una sola capa de tooltips, con teclado y Escape", () => {
  const layer = source("components/ui/TooltipLayer.tsx");

  assert.equal(source("components/shell/AppShell.tsx").match(/<TooltipLayer \/>/g).length, 1);
  assert.match(layer, /role="tooltip"/);
  assert.match(layer, /focus-visible/);
  assert.match(layer, /event\.key === "Escape"/);
  assert.doesNotMatch(layer, /style=\{/);
});

test("los botones de solo icono usan la capa comun y conservan su nombre accesible", () => {
  for (const file of ["components/ui/MoveButtons.tsx", "components/DeleteRecordButton.tsx", "components/QuickExportButton.tsx"]) {
    const code = source(file);

    assert.match(code, /data-tooltip=/, file);
    assert.match(code, /aria-label=/, file);
    assert.doesNotMatch(code, /<button[^>]*\stitle=/, file);
  }
});

test("el panel de exportacion es un dialogo con nombre, recibe el foco y lo devuelve", () => {
  const code = source("components/ExportButton.tsx");

  assert.match(code, /aria-haspopup="dialog"/);
  assert.match(code, /ref=\{panelRef\}\s+role="dialog"\s+aria-label="Exportar catálogo"\s+tabIndex=\{-1\}/);
  assert.match(code, /panelRef\.current\?\.focus\(\);/);
  assert.match(code, /trigger\?\.focus\(\);/);
});

test("FormField no reasigna claves al describir controles envueltos (no pierde el foco)", () => {
  const code = source("components/ui/FormField.tsx");

  assert.doesNotMatch(code, /\.\.\.Children\.(toArray|map)\(/);
  assert.match(code, /\.\.\.list\.map\(/);
});

test("en tactil los nombres cortados se pueden leer sin controles nuevos", () => {
  const layer = source("components/ui/TooltipLayer.tsx");
  const styles = source("app/globals.css");

  assert.match(layer, /addEventListener\("pointerup", onPointerUp\)/);
  assert.match(layer, /closest\("a, button, input, select, textarea, label, summary"\)/);
  assert.match(styles, /@media \(pointer: coarse\)[\s\S]*?\.truncate:not\(\[data-tooltip\], header nav \*\)[\s\S]*?white-space: normal;/);
});
