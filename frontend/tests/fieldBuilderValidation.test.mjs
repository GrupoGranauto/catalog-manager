// Fase 2, Paso C: validaciones inline del constructor de campos y errores del servidor junto al control (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { emptyDraft } from "../src/lib/calculatedFields.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const builder = await loadTsx("@/lib/fieldBuilder");
const names = await loadTsx("@/lib/fieldNames");
const { default: CatalogFieldEditor } = await loadTsx("@/components/CatalogFieldEditor");
const { default: CatalogFieldList } = await loadTsx("@/components/CatalogFieldList");

const { applyChanges, emptyRow, firstInvalidRow, firstProblemControl, saveRows, validateRows } = builder;

const count = (text, needle) => text.split(needle).length - 1;
const field = (campo_id, tipo, extra = {}) => ({ campo_id, nombre_campo: campo_id.toUpperCase(), etiqueta: campo_id, tipo, activo: true, ...extra });
const FIELDS = [field("nac", "DATE"), field("nom", "STRING")];
const named = (id, orden, nombre, etiqueta = nombre, extra = {}) => ({ ...emptyRow(id, orden), nombre_campo: nombre, etiqueta, ...extra });

const failResponse = (detail, status = 400) => ({ ok: false, status, json: async () => ({ detail }) });

function recorder(rows) {
  const state = new Map(rows.map((row) => [row.id, { ...row }]));

  return { state, onStatus: (id, changes) => state.set(id, { ...state.get(id), ...changes }) };
}

const outcomeOf = async (response) => {
  const rows = [named(1, 1, "A")];
  const recorded = recorder(rows);

  await saveRows(rows, FIELDS, async () => response, recorded.onStatus);

  return recorded.state.get(1);
};

const editor = (row, props = {}) => renderToStaticMarkup(createElement(CatalogFieldEditor, { row, position: 1, fields: FIELDS, calculatedEnabled: true, onChange: () => {}, ...props }));

// --- validaciones inline -------------------------------------------------------------------------------------------------

test("nombres repetidos entre borradores: se marcan ambos, sin distinguir mayusculas, y el otro no", () => {
  const rows = [named(1, 1, "APV", "a"), named(2, 2, "AGENCIA", "b"), named(3, 3, "apv", "c")];
  const validation = validateRows(rows, FIELDS);

  assert.equal(validation.get(1).nombre, names.MSG_NAME_DUPLICATE_DRAFT);
  assert.equal(validation.get(3).nombre, names.MSG_NAME_DUPLICATE_DRAFT);
  assert.equal(validation.has(2), false);
  assert.equal(firstInvalidRow(rows, FIELDS).row.id, 1, "se selecciona el primero");
});

test("un nombre contra un campo existente del catalogo: sin distinguir mayusculas; los campos desactivados no cuentan", () => {
  const existing = [field("apv_id", "STRING"), { ...field("viejo", "STRING"), activo: false }];

  assert.equal(validateRows([named(1, 1, "apv_id", "x")], existing).get(1).nombre, names.MSG_NAME_DUPLICATE_EXISTING);
  assert.equal(validateRows([named(1, 1, "APV_ID", "x")], existing).get(1).nombre, names.MSG_NAME_DUPLICATE_EXISTING);
  assert.equal(validateRows([named(1, 1, "VIEJO", "x")], existing).has(1), false, "como el backend, solo cuentan los campos activos");
  assert.equal(validateRows([named(1, 1, "OTRO", "x")], existing).has(1), false);
});

test("un campo ya creado en esta sesion cuenta como duplicado para los pendientes, aunque no se vuelva a validar", () => {
  const rows = [{ ...named(1, 1, "APV", "a"), status: "done" }, named(2, 2, "apv", "b")];
  const validation = validateRows(rows, FIELDS);

  assert.equal(validation.has(1), false);
  assert.equal(validation.get(2).nombre, names.MSG_NAME_DUPLICATE_DRAFT);
});

test("un nombre reservado o con formato invalido recibe su propio mensaje, no el de duplicado", () => {
  const rows = [named(1, 1, "registro_id", "a"), named(2, 2, "REGISTRO_ID", "b"), named(3, 3, "APV ID", "c"), named(4, 4, "APV ID", "d")];
  const validation = validateRows(rows, FIELDS);

  assert.equal(validation.get(1).nombre, names.MSG_NAME_RESERVED);
  assert.equal(validation.get(2).nombre, names.MSG_NAME_RESERVED);
  assert.equal(validation.get(3).nombre, names.MSG_NAME_SPACES);
  assert.equal(validation.get(4).nombre, names.MSG_NAME_SPACES);
});

test("el primer campo invalido indica a que control llevar el foco", () => {
  assert.equal(firstInvalidRow([named(1, 1, "A", "a"), emptyRow(2, 2)], FIELDS).control, "nombre");
  assert.equal(firstInvalidRow([named(1, 1, "A", "")], FIELDS).control, "etiqueta");

  const calc = { ...named(1, 1, "EDAD", "Edad"), kind: "calculated", draft: emptyDraft("AGE") };

  assert.equal(firstInvalidRow([calc], FIELDS).control, "formula");
  assert.equal(firstProblemControl({ formula: "x" }), "formula");
  assert.equal(firstProblemControl({}), null);
  assert.equal(firstInvalidRow([named(1, 1, "A", "a"), named(2, 2, "B", "b")], FIELDS), null);
});

test("con un problema en cualquier campo no se envia nada: el formulario se detiene antes de guardar", () => {
  const rows = [named(1, 1, "APV", "a"), named(2, 2, "apv", "b"), named(3, 3, "OK", "c")];

  assert.ok(firstInvalidRow(rows, FIELDS));

  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /if \(invalid\) \{[\s\S]*?return;\s*\}\s*saving\.current = true;/);
});

// --- errores del servidor junto al control -------------------------------------------------------------------------------

test("un 409 de nombre duplicado se asocia al nombre y marca el campo con error", async () => {
  const row = await outcomeOf(failResponse("Ya existe un campo con el nombre 'A' en este catalogo", 409));

  assert.equal(row.status, "error");
  assert.equal(row.errorField, "nombre");
  assert.equal(row.error, "Ya existe un campo con el nombre 'A' en este catalogo", "se conserva el mensaje real del backend");
});

test("un 400 de formato o de nombre reservado se asocia al nombre; uno de tipo, al tipo", async () => {
  assert.equal((await outcomeOf(failResponse("El nombre del campo no es válido: use solo letras, números y guion bajo, empiece con una letra y no pase de 64 caracteres.", 400))).errorField, "nombre");
  assert.equal((await outcomeOf(failResponse("El nombre del campo está reservado.", 400))).errorField, "nombre");
  assert.equal((await outcomeOf(failResponse("La tabla física ya tiene una columna con ese nombre y otro tipo de dato. Usa el mismo tipo de la columna o elige otro nombre.", 409))).errorField, "nombre");
  assert.equal((await outcomeOf(failResponse("Tipo no soportado: RARO", 400))).errorField, "tipo");
});

test("lo que no se puede asociar a un control se muestra completo como error del campo", async () => {
  for (const [detail, status] of [["Ya existe un campo con el orden 3 en este catalogo", 409], ["Algo inesperado", 400], ["Ya existe un campo con el nombre 'A' en este catalogo", 500]]) {
    const row = await outcomeOf(failResponse(detail, status));

    assert.equal(row.status, "error");
    assert.equal(row.errorField, undefined, `${status} ${detail}`);
    assert.equal(row.error, detail);
  }
});

test("un detalle que no es texto nunca se muestra como [object Object]", async () => {
  const withMessage = await outcomeOf(failResponse({ code: "x", message: "No tienes permiso para esta acción" }, 403));

  assert.equal(withMessage.error, "No tienes permiso para esta acción");
  assert.equal(withMessage.errorField, undefined);
  assert.equal((await outcomeOf(failResponse({ raro: true }, 400))).error, builder.MSG_CREATE_FAILED);
});

test("el error del servidor del nombre o del tipo se retira al editar ese control; el general no", () => {
  const nameError = { ...named(1, 1, "A"), status: "error", error: "Ya existe un campo con el nombre 'A'", errorField: "nombre" };

  assert.deepEqual(applyChanges(nameError, { nombre_campo: "B" }), { nombre_campo: "B", status: "idle", error: undefined, errorField: undefined });
  assert.deepEqual(applyChanges(nameError, { etiqueta: "x" }), { etiqueta: "x" });

  const typeError = { ...nameError, errorField: "tipo" };

  assert.equal(applyChanges(typeError, { tipo: "INT64" }).status, "idle");
  assert.deepEqual(applyChanges(typeError, { nombre_campo: "B" }), { nombre_campo: "B" });

  const general = { ...named(1, 1, "A"), status: "error", error: "Algo inesperado" };

  assert.deepEqual(applyChanges(general, { nombre_campo: "B" }), { nombre_campo: "B" });
  assert.deepEqual(applyChanges({ ...named(1, 1, "A"), status: "idle" }, { nombre_campo: "B" }), { nombre_campo: "B" });
});

test("el editor muestra el error del servidor del nombre junto al control, sin duplicarlo arriba", () => {
  const row = { ...named(1, 1, "A"), status: "error", error: "Ya existe un campo con el nombre 'A' en este catalogo", errorField: "nombre" };
  const markup = editor(row);

  assert.equal(count(markup, "Ya existe un campo con el nombre"), 1);
  assert.equal(count(markup, 'aria-invalid="true"'), 1);
  assert.doesNotMatch(markup, /role="alert"/);

  const typed = editor({ ...row, errorField: "tipo", error: "Tipo no soportado: X" });

  assert.match(typed, /<select id="tipo-1"[^>]*aria-invalid="true"/);
  assert.equal(count(typed, "Tipo no soportado"), 1);

  const general = editor({ ...row, errorField: undefined });

  assert.match(general, /role="alert"[^>]*>Ya existe un campo con el nombre/);
  assert.doesNotMatch(general, /aria-invalid="true"/);
});

test("el editor muestra los problemas del nombre junto al control", () => {
  for (const [value, message] of [["APV ID", names.MSG_NAME_SPACES], ["registro_id", names.MSG_NAME_RESERVED], ["apv", names.MSG_NAME_DUPLICATE_DRAFT]]) {
    const markup = editor(named(1, 1, value), { problems: { nombre: message } });

    assert.equal(count(markup, message), 1, value);
    assert.match(markup, /<input id="nombre-1"[^>]*aria-invalid="true"/);
  }
});

test("el pattern del campo Nombre es la regla estricta del backend (empieza con letra, sin guion, 64)", () => {
  const pattern = source("components/CatalogFieldEditor.tsx").match(/\bpattern="([^"]*)"/)[1];

  assert.equal(pattern, names.FIELD_NAME_SOURCE);
});

test("la lista marca con Revisar los campos con nombre invalido, reservado o repetido", () => {
  const rows = [named(1, 1, "APV"), named(2, 2, "OK"), named(3, 3, "apv")];
  const invalidIds = [...validateRows(rows, FIELDS).keys()];
  const markup = renderToStaticMarkup(CatalogFieldList({ rows, fields: FIELDS, selectedId: 2, onSelect: () => {}, onAdd: () => {}, onRemove: () => {}, invalidIds }));

  assert.deepEqual(invalidIds, [1, 3]);
  assert.equal(count(markup, "Revisar"), 2);
});

test("el formulario avisa en vivo solo del nombre con algo escrito, lleva el foco y marca la lista", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /return hasName\(row\) && all\.nombre \? \{ nombre: all\.nombre \} : \{\};/);
  assert.match(form, /document\.getElementById\(`\$\{focusRequest\.control\}-\$\{focusRequest\.id\}`\)\?\.focus\(\)/);
  assert.match(form, /requestFocus\(invalid\.row\.id, invalid\.control\)/);
  assert.match(form, /requestFocus\(result\.failedId, failed\.control\)/);
  assert.match(form, /onChange=\{\(changes\) => changeRow\(selected\.id, applyChanges\(selected, changes\)\)\}/);
  assert.match(form, /invalidIds=\{invalidIds\}/);
});

// --- tipos amigables -----------------------------------------------------------------------------------------------------

test("el badge de tipo de la lista de campos muestra el nombre amigable con el tipo real", async () => {
  const { default: FieldTypeBadge } = await loadTsx("@/components/ui/FieldTypeBadge");
  const labels = {
    STRING: "Texto (STRING)",
    INT64: "Entero (INT64)",
    NUMERIC: "Decimal (NUMERIC)",
    BOOL: "Sí / No (BOOL)",
    DATE: "Fecha (DATE)",
    DATETIME: "Fecha y hora (DATETIME)",
    TIMESTAMP: "Timestamp (TIMESTAMP)",
    IMAGEN: "Imagen (IMAGEN)",
  };

  for (const [tipo, label] of Object.entries(labels)) {
    assert.ok(renderToStaticMarkup(createElement(FieldTypeBadge, { tipo })).includes(`>${label}</span>`), tipo);
  }

  assert.ok(renderToStaticMarkup(createElement(FieldTypeBadge, { tipo: "int64" })).includes(">Entero (INT64)</span>"), "tambien en minusculas");
  assert.ok(renderToStaticMarkup(createElement(FieldTypeBadge, { tipo: "RARO" })).includes(">RARO</span>"), "un tipo desconocido se muestra tal cual");
});

test("editar campo usa los mismos nombres amigables y manda el tipo real", () => {
  const edit = source("components/EditCatalogFieldForm.tsx");

  assert.match(edit, /\{fieldTypeLabel\(type\)\}/);
  assert.match(edit, /value=\{fieldTypeLabel\(\(formulaChanged \? resultTypeOf\(draft, fields\) : null\) \?\? field\.tipo\)\}/);
  assert.match(edit, /<option key=\{type\} value=\{type\}>/, "el valor del option sigue siendo el tipo real");
  assert.match(edit, /typeToSend\(typeLock, field\.tipo, String\(formData\.get\("tipo"\) \|\| ""\)\)/);
});

test("los nombres amigables viven en un solo helper (lib/fieldTypes.ts) que reutilizan la lista, el editor y la edicion", async () => {
  for (const file of ["components/ui/FieldTypeBadge.tsx", "components/EditCatalogFieldForm.tsx", "components/CatalogFieldEditor.tsx"]) {
    assert.match(source(file), /fieldTypeLabel/, file);
    assert.doesNotMatch(source(file), /"Entero"|"Decimal"|"Texto"|Sí \/ No/, `${file}: sin etiquetas propias`);
  }

  const { FIELD_TYPES, SQL_TYPE_OF } = await import("../src/lib/fieldTypes.ts");

  assert.equal(FIELD_TYPES.includes("FLOAT64"), false, "no existe FLOAT64");
  assert.equal("FLOAT64" in SQL_TYPE_OF, false);
});
