// Funciones operativas: «Guardar y cerrar» / «Guardar y agregar otro» (sin escrituras duplicadas) y reglas de los filtros guardados.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { json, mountRecordForm } from "./helpers/recordFormHarness.mjs";
import { applicableView, currentDefinition, defaultSet, isUntouched } from "../src/lib/savedFilters.ts";

const source = (file) => readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8").replaceAll("\r\n", "\n");

const FIELDS = [{ campo_id: "c1", nombre_campo: "NOMBRE", etiqueta: "Nombre", tipo: "STRING", activo: true, obligatorio: false, orden: 1 }];

async function capture(respond = () => json({ registro_id: "r-synthetic" })) {
  const saved = [];
  const view = await mountRecordForm({ fields: FIELDS, onSaved: (another) => saved.push(another) }, respond);

  view.type("NOMBRE", "sintetico");

  return { view, saved };
}

test("Guardar y cerrar avisa a quien abrio el formulario, sin navegar", async () => {
  const { view, saved } = await capture();

  await view.submit();

  assert.deepEqual([view.posts().length, saved, view.navigations], [1, [false], []]);
});

test("Guardar y agregar otro guarda UNA vez y lo marca; un segundo envio no repite el alta", async () => {
  const { view, saved } = await capture();

  await view.submitAnother();
  await view.submit();          // el formulario ya guardado no vuelve a enviar (el siguiente es uno nuevo)

  assert.deepEqual([view.posts().length, saved], [1, [true]]);
});

test("doble clic en Guardar y agregar otro: un solo POST", async () => {
  const { view, saved } = await capture();

  await Promise.all([view.submitAnother(), view.submitAnother()]);

  assert.deepEqual([view.posts().length, saved], [1, [true]]);
});

test("un rechazo no avisa como guardado y conserva lo capturado", async () => {
  const { view, saved } = await capture(() => json({ detail: "No valido" }, 400));

  await view.submitAnother();

  assert.deepEqual([saved, view.shown("NOMBRE")], [[], "sintetico"]);
  assert.match(view.alerts(), /No valido/);
});

test("la edicion en ventana se cierra tras guardar aunque el formulario siga ocupado; «Cancelar» y la X esperan al guardado; el alta ya no tiene ventana", () => {
  const edit = source("components/RecordEditDialog.tsx");

  assert.match(edit, /const saved = useCallback\(\(\) => \{\s*busy\.current = false;\s*setSaving\(false\);\s*setTarget\(null\);/);
  assert.match(edit, /const close = useCallback\(\(\) => \{\s*if \(!busy\.current\) \{\s*setTarget\(null\);/);
  assert.match(edit, /onSaved=\{saved\}\s*onDismiss=\{close\}/);
  assert.match(edit, /onClose=\{\(\) => requestLeave\(close\)\}/);
  assert.doesNotMatch(source("components/RecordCapture.tsx"), /dialog/);
});

test("eliminar un conjunto pide confirmacion; el del catalogo solo se ofrece a administracion", () => {
  const panel = source("components/SavedFilters.tsx");

  assert.match(panel, /\{\(!ofCatalog \|\| canManage\) && \(/);
  assert.match(panel, /onClick=\{\(\) => setDoomed\(\{ set, label, ofCatalog \}\)\}/);
  assert.match(panel, /<ConfirmDialog\s+open=\{doomed !== null\}/);
  assert.match(panel, /loading=\{deleting\}/);
  assert.match(panel, /method: "DELETE"/);
  assert.equal(panel.match(/method: "DELETE"/g).length, 1);
});

const SET = (name, extra = {}) => ({ id: name, name, default: false, definition: { search: name, filters: [] }, ...extra });

test("predeterminado: el propio y, sin el, el del catalogo; sin tabla no hay ninguno", () => {
  const catalog = SET("catalogo", { default: true });

  assert.equal(defaultSet({ available: true, catalog_default: catalog, sets: [SET("a"), SET("b", { default: true })] }).name, "b");
  assert.equal(defaultSet({ available: true, catalog_default: catalog, sets: [SET("a")] }).name, "catalogo");
  assert.equal(defaultSet({ available: false, catalog_default: catalog, sets: [] }), null);
});

test("aplicar un conjunto omite campos que ya no existen y el estado solo vale si el catalogo conserva bajas", () => {
  const definition = { search: "x", estado: "inactivos", filters: [{ field: "NOMBRE", value: "a" }, { field: "BORRADO", value: "b" }] };

  assert.deepEqual(applicableView(definition, ["NOMBRE"], true), { search: "x", filters: [{ field: "NOMBRE", value: "a" }], recordState: "inactivos", omitted: 1 });
  assert.equal(applicableView(definition, ["NOMBRE"], false).recordState, "activos");
});

test("lo que se guarda y cuando la vista sigue intacta", () => {
  assert.deepEqual(currentDefinition({ search: " a ", filters: [], recordState: "todos" }, true), { search: "a", filters: [], estado: "todos" });
  assert.deepEqual(currentDefinition({ search: "", filters: [], recordState: "todos" }, false), { search: "", filters: [] });
  assert.equal(isUntouched({ search: "", filters: [], recordState: "activos" }), true);
  assert.equal(isUntouched({ search: "a", filters: [], recordState: "activos" }), false);
});
