// D6: foto guardada visible y «Quitar selección». Datos sinteticos y red simulada.
import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";
import { json, mountRecordForm } from "./helpers/recordFormHarness.mjs";

const FIELDS = [
  { campo_id: "n", nombre_campo: "NOMBRE", etiqueta: "Nombre", tipo: "STRING", obligatorio: false },
  { campo_id: "f", nombre_campo: "FOTO", etiqueta: "Foto", tipo: "IMAGEN", obligatorio: false },
];
const named = (name) => (element) => element.type?.name === name;

test("al editar se pide la foto guardada del registro; sin foto o en el alta, no", async () => {
  const edit = await mountRecordForm({ fields: FIELDS, mode: "edit", registroId: "reg-1", initialData: { NOMBRE: "Ana", FOTO: "ana.png" } }, () => json({}));
  const [photo] = edit.elements(named("SavedRecordPhoto"));

  assert.deepEqual(photo.props, { catalogId: "cat-synthetic", registroId: "reg-1", fieldName: "FOTO", label: "Foto" });

  for (const props of [{ mode: "edit", registroId: "reg-1", initialData: { FOTO: null } }, { mode: "create" }]) {
    const form = await mountRecordForm({ fields: FIELDS, ...props }, () => json({}));

    assert.equal(form.elements(named("SavedRecordPhoto")).length, 0);
  }
});

test("solo la foto de un registro ofrece «Quitar selección», y no aparece sin archivo elegido", async () => {
  const form = await mountRecordForm({ fields: FIELDS }, () => json({}));

  assert.equal(form.elements(named("UploadZone"))[0].props.clearable, true);

  const { default: UploadZone } = await loadTsx("@/components/ui/UploadZone");

  assert.ok(!renderToStaticMarkup(createElement(UploadZone, { id: "f", name: "f", title: "t", clearable: true })).includes("Quitar"));

  for (const file of ["components/ImportRecordsForm.tsx", "components/NewCatalogForm.tsx", "components/ui/PhotoField.tsx"]) {
    assert.ok(!readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8").includes("clearable"), file);
  }
});

test("mientras carga, la foto guardada anuncia su estado", async () => {
  const { default: SavedRecordPhoto, PHOTO_MESSAGES } = await loadTsx("@/components/SavedRecordPhoto");
  const html = renderToStaticMarkup(createElement(SavedRecordPhoto, { catalogId: "c", registroId: "r", fieldName: "FOTO", label: "Foto" }));

  assert.match(html, /role="status"/);
  assert.ok(html.includes(PHOTO_MESSAGES.loading));
});
