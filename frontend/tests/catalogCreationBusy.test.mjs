// CATALOG-CREATION-BUSY-UX: aviso propio para 409 CATALOG_CREATION_BUSY al crear un catalogo (`npm test`).
// Evidencia: UNIT TEST (logica pura, render estatico y guardas sobre el codigo fuente). El backend no se toca.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { parseApiError } from "../src/lib/accessAdmin.ts";
import {
  CODE_CATALOG_CREATION_BUSY,
  MSG_CREATION_BUSY_BODY,
  MSG_CREATION_BUSY_RETRY,
  MSG_CREATION_BUSY_REVIEW,
  MSG_CREATION_BUSY_TITLE,
  catalogListPath,
  isCatalogCreationBusy,
  nextBusyAttempt,
} from "../src/lib/catalogCreationBusy.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const { default: CatalogCreationBusyNotice } = await loadTsx("@/components/CatalogCreationBusyNotice");

const BUSY = { detail: { code: "CATALOG_CREATION_BUSY", message: "Otra operacion sobre los catalogos esta en curso. Intenta de nuevo en unos segundos." } };
const NAME = { detail: { code: "CATALOG_NAME_EXISTS", message: "Ya existe un catalogo con el nombre 'X' en esta organizacion" } };
const TABLE = { detail: { code: "CATALOG_TABLE_EXISTS", message: "Ya existe un catalogo usando la tabla 't' en esta organizacion" } };
const TAKEN = { detail: { code: "CATALOG_PHYSICAL_TABLE_TAKEN", message: "Ya existe un catalogo usando esa tabla en el dataset de destino" } };

const source = readFileSync(new URL("../src/components/NewCatalogForm.tsx", import.meta.url), "utf8");

test("solo el 409 con el codigo estable de contencion es BUSY", () => {
  assert.equal(CODE_CATALOG_CREATION_BUSY, "CATALOG_CREATION_BUSY");
  assert.equal(isCatalogCreationBusy(409, BUSY), true);
});

test("BUSY no se confunde con NAME_EXISTS, TABLE_EXISTS ni PHYSICAL_TABLE_TAKEN (siguen con su mensaje del backend)", () => {
  for (const body of [NAME, TABLE, TAKEN]) {
    assert.equal(isCatalogCreationBusy(409, body), false);
    assert.equal(parseApiError(409, body, "No se pudo crear el catálogo").message, body.detail.message);
  }
});

test("500, 403 y cuerpos extranos no son BUSY; el 500 sigue usando el manejo general", () => {
  assert.equal(isCatalogCreationBusy(500, BUSY), false);
  assert.equal(isCatalogCreationBusy(503, BUSY), false);
  assert.equal(isCatalogCreationBusy(403, BUSY), false);
  assert.equal(isCatalogCreationBusy(409, null), false);
  assert.equal(isCatalogCreationBusy(409, { detail: "CATALOG_CREATION_BUSY" }), false);
  assert.equal(isCatalogCreationBusy(409, { detail: { message: "Otra operacion" } }), false);
  assert.equal(isCatalogCreationBusy(409, { detail: [{ code: "CATALOG_CREATION_BUSY" }] }), false);
  assert.equal(parseApiError(500, null, "No se pudo crear el catálogo").message, "Ocurrió un error inesperado. Intenta de nuevo.");
});

test("el cliente conserva el codigo estable: se reconoce por `code`, nunca por el texto del mensaje", () => {
  assert.equal(parseApiError(409, BUSY, "x").code, "CATALOG_CREATION_BUSY");
  assert.equal(isCatalogCreationBusy(409, { detail: { code: "CATALOG_NAME_EXISTS", message: BUSY.detail.message } }), false);
});

test("secuencias de reintento: BUSY -> exito, BUSY -> conflicto real y BUSY -> BUSY", () => {
  const attempt = nextBusyAttempt(0, true);

  assert.equal(attempt, 1);                                  // primer intento: BUSY
  assert.equal(nextBusyAttempt(attempt, false), 0);          // reintento OK (o NAME/TABLE/K3/5xx): no queda aviso viejo
  assert.equal(nextBusyAttempt(attempt, true), 2);           // sigue ocupado: aviso nuevo (se vuelve a anunciar)
  assert.equal(nextBusyAttempt(0, false), 0);
});

test("el aviso usa el copy aprobado, role=alert y las dos acciones; no afirma que el catalogo exista ni usa jerga tecnica", () => {
  const html = renderToStaticMarkup(createElement(CatalogCreationBusyNotice, { organizationId: "org-1", retrying: false, onRetry() {} }));

  assert.match(html, /role="alert"/);
  assert.ok(html.includes(MSG_CREATION_BUSY_TITLE));
  assert.ok(html.includes(MSG_CREATION_BUSY_BODY));
  assert.ok(html.includes(MSG_CREATION_BUSY_RETRY));
  assert.ok(html.includes(MSG_CREATION_BUSY_REVIEW));
  assert.match(html, /href="\/organizations\/org-1"/);
  assert.doesNotMatch(html, /ya existe/i);
  assert.doesNotMatch(html, /lock|serializ|transaction|bigquery|retry budget|sql|stack/i);
  assert.doesNotMatch(html, /style=/);
  assert.equal(catalogListPath("a b"), "/organizations/a%20b");
});

test("el boton Volver a intentar se deshabilita mientras hay una solicitud", () => {
  const idle = renderToStaticMarkup(createElement(CatalogCreationBusyNotice, { organizationId: "o", retrying: false, onRetry() {} }));
  const busy = renderToStaticMarkup(createElement(CatalogCreationBusyNotice, { organizationId: "o", retrying: true, onRetry() {} }));

  assert.doesNotMatch(idle, /<button[^>]*\sdisabled=""/);
  assert.match(busy, /<button[^>]*disabled=""[^>]*>Volver a intentar/);
  assert.match(busy, /aria-disabled="true"/);
});

test("el reintento es manual y reutiliza el formulario: requestSubmit, sin temporizadores ni logica paralela", () => {
  assert.match(source, /formRef\.current\?\.requestSubmit\(\)/);
  assert.match(source, /ref=\{formRef\}/);
  assert.doesNotMatch(source, /setTimeout|setInterval|backoff/i);
  assert.equal((source.match(/authFetch\(/g) ?? []).length, 3);        // preview-file, import-file y POST /catalogs: sin llamadas nuevas
  assert.match(source, /submitGuard\.tryStart\(\)/);
});

test("BUSY se evalua ANTES que el dataset y el error general, en la importacion y en la alta, y no borra el formulario", () => {
  const checks = [...source.matchAll(/isCatalogCreationBusy\(response\.status, errorData\)/g)];

  assert.equal(checks.length, 2);

  for (const match of checks) {
    assert.match(source.slice(match.index, match.index + 300), /busyOutcome = true;\s*return;/);
  }

  // Los datos viven en campos no controlados dentro del <form>, que no se desmonta: no hay reset ni redireccion en el camino BUSY.
  assert.doesNotMatch(source, /\.reset\(\)/);
  assert.match(source, /\{busyAttempt > 0 && <CatalogCreationBusyNotice key=\{busyAttempt\}/);
});

test("el error general usa Alert (danger), que se anuncia con role=alert", () => {
  assert.match(source, /\{error && \(\s*<Alert tone="danger">/);          // Alert (danger) lleva role="alert" por omision
});
