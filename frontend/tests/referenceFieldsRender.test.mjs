// CAT-LOOKUP etapa 4: render estatico (react-dom/server) de los componentes de referencias con datos sinteticos.
import assert from "node:assert/strict";
import { test } from "node:test";

import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";

// El modulo de autenticacion inicializa Firebase al importarse: valores sinteticos, nada sale a la red en un render estatico.
Object.assign(process.env, {
  NEXT_PUBLIC_FIREBASE_API_KEY: "synthetic",
  NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: "synthetic.firebaseapp.com",
  NEXT_PUBLIC_FIREBASE_PROJECT_ID: "synthetic",
  NEXT_PUBLIC_FIREBASE_APP_ID: "1:1:web:1",
});

const { loadTsx } = await import("./helpers/loadTsx.mjs");
const { default: ReferenceStatusBadge } = await loadTsx("@/components/ReferenceStatusBadge");
const { default: ReferenceSelect } = await loadTsx("@/components/ReferenceSelect");

test("la insignia de estado comunica el estado con texto", () => {
  for (const [state, text] of [["OK", "Válida"], ["VACIA", "Vacía"], ["NO_ENCONTRADA", "No encontrada"], ["CONFLICTO", "Llave repetida en origen"], ["INACTIVA", "Inactiva"]]) {
    assert.match(renderToStaticMarkup(createElement(ReferenceStatusBadge, { state })), new RegExp(text));
  }
});

test("el selector cerrado muestra la presentacion y la llave guardadas y envia solo la llave", () => {
  const html = renderToStaticMarkup(createElement(ReferenceSelect, { catalogId: "c", campoId: "f", name: "CLIENTE", id: "CLIENTE", initialKey: "A1", initialLabel: "Acme" }));

  assert.match(html, /<input type="hidden" name="CLIENTE" value="A1"\/>/);
  assert.match(html, /value="Acme · A1"/);
  assert.match(html, /role="combobox"/);
  assert.match(html, /aria-expanded="false"/);
  assert.doesNotMatch(html, /role="listbox"/);
  assert.match(html, /Quitar/);
});

test("el selector obligatorio no ofrece quitar y uno vacio invita a seleccionar", () => {
  const required = renderToStaticMarkup(createElement(ReferenceSelect, { catalogId: "c", campoId: "f", name: "CLIENTE", required: true, initialKey: "A1", initialLabel: "Acme" }));
  const empty = renderToStaticMarkup(createElement(ReferenceSelect, { catalogId: "c", campoId: "f", name: "CLIENTE" }));

  assert.doesNotMatch(required, /Quitar/);
  assert.match(required, /aria-required="true"/);
  assert.match(empty, /<input type="hidden" name="CLIENTE" value=""\/>/);
  assert.match(empty, /placeholder="Seleccionar"/);
  assert.doesNotMatch(empty, /Quitar/);
});

test("una referencia heredada no valida se ve con su estado y el selector deshabilitado no se puede cambiar", () => {
  const stale = renderToStaticMarkup(createElement(ReferenceSelect, { catalogId: "c", campoId: "f", name: "CLIENTE", initialKey: "ZZ", initialState: "NO_ENCONTRADA" }));
  const locked = renderToStaticMarkup(createElement(ReferenceSelect, { catalogId: "c", campoId: "f", name: "CLIENTE", initialKey: "A1", initialLabel: "Acme", disabled: true }));

  assert.match(stale, /No encontrada/);
  assert.match(stale, /value="ZZ"/);
  assert.match(locked, /disabled=""/);
  assert.doesNotMatch(locked, /Quitar/);
});
