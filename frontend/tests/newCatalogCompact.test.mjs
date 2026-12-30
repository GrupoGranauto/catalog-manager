// Fase 4B — Nuevo catalogo compacto: cuatro secciones apiladas, pares de campos por fila desde md, ayudas junto a su control, UploadZone compacta opt-in y selector de destino
// integrado. Solo presentacion: ningun control funcional nuevo y los demas usos de UploadZone y del selector quedan iguales (`npm test`).
// Evidencia: UNIT TEST (render estatico y codigo fuente). El resultado visual se mide en QA de Chromium.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { datasetReducer, initialDatasetState } from "../src/lib/catalogDataset.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");
const html = (element) => renderToStaticMarkup(element);

const { default: UploadZone } = await loadTsx("@/components/ui/UploadZone");
const { default: CatalogDatasetSelector } = await loadTsx("@/components/CatalogDatasetSelector");

const ORG = "orgA";
const ready = datasetReducer(initialDatasetState(ORG), {
  type: "loaded",
  organizationId: ORG,
  status: 200,
  body: { project: "proyecto-qa", datasets: [{ dataset: "raw_a", is_default: true }, { dataset: "raw_b", is_default: false }] },
});
const selector = (state, props = {}) => html(createElement(CatalogDatasetSelector, { state, onChange: () => {}, onRetry: () => {}, ...props }));
const zone = (props = {}) => html(createElement(UploadZone, { id: "archivo", name: "archivo", title: "Arrastra", hint: "CSV", ...props }));

test("UploadZone: la variante compacta es opt-in y conserva el input real", () => {
  const normal = zone();
  const compact = zone({ compact: true });

  assert.match(normal, /flex-col items-center justify-center py-6 text-center/, "sin la prop, la zona sigue igual");
  assert.match(normal, /h-8 w-8 text-primary/);
  assert.doesNotMatch(normal, /py-3/);

  assert.match(compact, /flex-row items-center gap-3 py-3 text-left/);
  assert.match(compact, /h-5 w-5 shrink-0 text-primary/);

  for (const markup of [normal, compact]) {
    assert.match(markup, /<input id="archivo" type="file"[^>]*name="archivo"/);
    assert.match(markup, /<label[^>]*for="archivo"/);
    assert.equal((markup.match(/<input/g) ?? []).length, 1, "un solo input, ningun control nuevo");
    assert.equal((markup.match(/<button/g) ?? []).length, 0);
  }
});

test("UploadZone: los demas formularios no adoptan la variante compacta", () => {
  for (const name of ["DynamicRecordForm", "ImportRecordsForm"]) {
    assert.doesNotMatch(source(`components/${name}.tsx`), /\bcompact\b/, name);
  }
});

test("CatalogDatasetSelector: sin embedded conserva su seccion; embebido comparte fila y no duplica la seccion", () => {
  const standalone = selector(ready);
  const embedded = selector(ready, { embedded: true });

  assert.match(standalone, /<h2[^>]*>Destino<\/h2>/);
  assert.match(standalone, /class="grid gap-5"/);

  assert.doesNotMatch(embedded, /<h2/);
  assert.match(embedded, /class="grid gap-x-6 gap-y-4 md:grid-cols-2"/);
  assert.match(embedded, /<input[^>]*id="dataset_project"/);
  assert.match(embedded, /<select[^>]*id="dataset_bigquery"/);

  const loading = selector(initialDatasetState(ORG), { embedded: true });

  assert.match(loading, /class="grid gap-4"/, "los avisos no se parten en dos columnas");
  assert.match(loading, /role="status"/);
});

test("NewCatalogForm: cuatro secciones apiladas con filete, pares por fila y descripcion compacta", () => {
  const form = source("components/NewCatalogForm.tsx");
  const titles = [...form.matchAll(/<SectionCard\s+layout="stack"\s+(?:className=\{SECTION_RULE\}\s+)?title="([^"]+)"/g)].map((match) => match[1]);

  assert.deepEqual(titles, ["Configuración", "Destino y datos", "Generar desde archivo (opcional)", "Imágenes"]);
  assert.equal((form.match(/<SectionCard\b/g) ?? []).length, 5, "las 4 del formulario y la del resultado de importacion (sin cambios)");
  assert.match(form, /const TWO_COLUMNS = "grid gap-x-6 gap-y-4 md:grid-cols-2";/, "una columna en movil y dos desde md");
  assert.equal((form.match(/className=\{TWO_COLUMNS\}/g) ?? []).length, 2, "tipo+vigencia y nombre+tabla");

  // las dos secciones opcionales comparten fila desde lg (un solo filete) y los campos de imagen pasan a una columna dentro de esa media columna
  assert.match(form, /const OPTIONAL_ROW = `\$\{SECTION_RULE\} grid gap-x-6 gap-y-4 lg:grid-cols-2`;/);
  assert.match(form, /<div className=\{OPTIONAL_ROW\}>\s*<SectionCard layout="stack" title="Generar desde archivo \(opcional\)">[\s\S]*<SectionCard layout="stack" title="Imágenes">/);
  assert.match(form, /const IMAGE_FIELDS = "grid gap-x-6 gap-y-4 md:grid-cols-2 lg:grid-cols-1";/);
  assert.match(form, /<div className=\{IMAGE_FIELDS\}>/);
  assert.match(form, /<p data-import-help className=\{`mt-2 \$\{HELP\}`\}>\s*Sube un \.csv o \.xlsx: la primera fila se usa como nombres de campo/, "la explicacion del archivo queda debajo de su zona");
  assert.match(form, /<CatalogDatasetSelector[\s\S]*?embedded\s*\/>/, "proyecto y dataset en una fila");
  assert.match(form, /id="descripcion"[\s\S]*?rows=\{2\}/);
  assert.match(form, /hint="Formatos aceptados: CSV, XLSX"\s*compact\s*\/>/);

  // tipo y vigencia en la misma fila; nombre antes que tabla y la descripcion despues, a ancho completo
  const config = form.slice(form.indexOf('title="Configuración"'), form.indexOf('title="Destino y datos"'));

  assert.match(config, /ariaLabel="Tipo de catálogo"[\s\S]*ariaLabel="Vigencia del catálogo"/);
  assert.ok(form.indexOf('htmlFor="nombre"') < form.indexOf('htmlFor="tabla_bigquery"'));
  assert.ok(form.indexOf('htmlFor="tabla_bigquery"') < form.indexOf('htmlFor="descripcion"'));
});

test("NewCatalogForm: el formulario completo, con su pie, va en una sola caja blanca (regla AI DS 18/12/2026)", () => {
  const form = source("components/NewCatalogForm.tsx");

  assert.match(form, /const FORM_BOX = "space-y-4 rounded-lg border border-line bg-surface p-4 sm:p-6";/, "tarjeta blanca con borde, 16 px bajo 640 px y 24 px desde sm");
  assert.equal((form.match(/<form\b/g) ?? []).length, 1, "un solo formulario");
  assert.match(form, /<form\b[\s\S]*?\bnoValidate\s+className=\{FORM_BOX\}\s*>/, "la caja es el propio formulario: campos y pie quedan dentro");
  assert.ok(form.indexOf("<FormActions") > form.indexOf("<form"), "el pie de acciones esta dentro de la caja");
  assert.ok(form.indexOf("<FormActions") < form.indexOf("</form>"), "el pie de acciones esta dentro de la caja");
  assert.equal((form.match(/FORM_BOX/g) ?? []).length, 2, "la caja se declara y se usa una sola vez: sin cajas anidadas, las secciones siguen separadas por filete");
});

test("NewCatalogForm: las ayudas quedan junto a su control y conservan sus atributos", () => {
  const form = source("components/NewCatalogForm.tsx");

  for (const marker of ["data-catalog-type-help", "data-historic-no-objectives", "data-import-normal-only", "data-vigencia-help", "data-historic-blocked", "data-historic-next-steps", "data-objectives-no-images"]) {
    assert.match(form, new RegExp(`${marker}[^>]*className=\\{HELP\\}`), marker);
  }

  assert.match(form, /<div className="mt-2 space-y-1">\s*<p data-catalog-type-help/);
  assert.match(form, /<div className="mt-2 space-y-1">\s*<p data-vigencia-help/);
});

test("NewCatalogForm: ningun control funcional nuevo", () => {
  const form = source("components/NewCatalogForm.tsx");
  const count = (pattern) => (form.match(pattern) ?? []).length;

  // El tercero es la modalidad Simple / Plan de objetivos (D06, aprobada por el Owner; apagada por omisión).
  assert.equal(count(/<SegmentedControl</g), 3);
  assert.equal(count(/<UploadZone\b/g), 1);
  // Gestion de registros (autorizado por el Owner): casilla «Conservar registros dados de baja» y los dos nombres de campo del historico automatico.
  // La novena, autorizada por el Owner (30-12): «Varias filas pueden compartir la misma foto», solo al crear desde archivo.
  assert.equal(count(/<input\b/g), 9, "nombre, tabla, permite_imagenes, campo_nombre_imagen, carpeta, fotos_compartidas, conserva_bajas, campo_fecha_inicio y campo_disparador");
  assert.equal(count(/<textarea\b/g), 1);
  assert.equal(count(/<select\b/g), 0, "las columnas del archivo se configuran en ImportPreview (importador avanzado)");
  assert.equal(count(/<button\b/g), 2, "continuar (vista de exito) y cancelar");
  assert.equal(count(/<LoadingButton\b/g), 1);
});
