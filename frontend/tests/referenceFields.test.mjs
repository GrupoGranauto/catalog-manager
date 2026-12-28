// CAT-LOOKUP etapa 4: referencias entre catalogos. Logica pura, contrato con el backend y reglas de la interfaz (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  REFERENCE_STATE_LABEL,
  REFERENCE_STATE_TONE,
  buildReferencePayload,
  consumersNote,
  keyActionOf,
  declaredKey,
  incomingSummary,
  isReferenceField,
  keyCandidates,
  optionLabel,
  optionValue,
  optionsUrl,
  presentationCandidates,
  referenceCellOf,
  referenceFailureCode,
  referenceFailureMessage,
  referencesEnabled,
  reservedKey,
  stateLabel,
  stateTone,
  validateReferenceDraft,
} from "../src/lib/referenceFields.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));
const backend = (path) => read(new URL(`../../backend/app/${path}`, import.meta.url));

const field = (campo_id, nombre_campo, tipo = "STRING", extra = {}) => ({ campo_id, catalogo_id: "c", nombre_campo, etiqueta: nombre_campo, tipo, obligatorio: false, orden: 1, activo: true, ...extra });

test("los estados del frontend son los de la vista del backend", () => {
  const block = backend("services/reference_view.py");
  const states = Object.fromEntries([...block.matchAll(/^STATE_\w+ = "(\w+)"/gm)].map((m) => [m[1], true]));

  assert.deepEqual(Object.keys(REFERENCE_STATE_LABEL).sort(), Object.keys(states).sort());
  assert.deepEqual(Object.keys(REFERENCE_STATE_TONE).sort(), Object.keys(states).sort());
});

test("estados textuales aprobados (no solo color)", () => {
  assert.equal(stateLabel("OK"), "Válida");
  assert.equal(stateLabel("CONFLICTO"), "Llave repetida en origen");
  assert.equal(stateLabel("NO_ENCONTRADA"), "No encontrada");
  assert.equal(stateLabel("INACTIVA"), "Inactiva");
  assert.equal(stateLabel("VACIA"), "Vacía");
  assert.equal(stateLabel("otra"), "Sin estado");
  assert.equal(stateLabel(null), "Sin estado");
  assert.equal(stateTone("OK"), "success");
  assert.equal(stateTone("zzz"), "neutral");
});

test("la interfaz solo se habilita si el backend lo anuncia", () => {
  assert.equal(referencesEnabled(undefined), false);
  assert.equal(referencesEnabled({}), false);
  assert.equal(referencesEnabled({ capabilities: {} }), false);
  assert.equal(referencesEnabled({ capabilities: { idempotent_create: true } }), false);
  assert.equal(referencesEnabled({ capabilities: { reference_keys: false } }), false);
  assert.equal(referencesEnabled({ capabilities: { reference_keys: true } }), true);
  assert.equal(isReferenceField(field("a", "A", "STRING", { es_referencia: true })), true);
  assert.equal(isReferenceField(field("a", "A")), false);
});

test("celda de referencia: presentacion y estado del servidor, sin inventar", () => {
  const row = { CLIENTE: "A1", _referencias: { CLIENTE: { presentacion: "Acme", estado: "OK" }, OTRO: { presentacion: null, estado: "NO_ENCONTRADA" } } };

  assert.deepEqual(referenceCellOf(row, "CLIENTE"), { presentacion: "Acme", estado: "OK" });
  assert.deepEqual(referenceCellOf(row, "OTRO"), { presentacion: null, estado: "NO_ENCONTRADA" });
  assert.equal(referenceCellOf(row, "NADA"), null);
  assert.equal(referenceCellOf({ CLIENTE: "A1" }, "CLIENTE"), null);
  assert.equal(referenceCellOf(null, "CLIENTE"), null);
});

test("opciones: nombre antes que la llave y la llave es lo que se envia", () => {
  assert.equal(optionLabel({ llave: "A1", presentacion: "Acme" }), "Acme · A1");
  assert.equal(optionLabel({ llave: 10, presentacion: "Centro" }), "Centro · 10");
  assert.equal(optionLabel({ llave: "A1", presentacion: "  " }), "A1");
  assert.equal(optionLabel({ llave: "A1", presentacion: null }), "A1");
  assert.equal(optionValue({ llave: 10, presentacion: "Centro" }), "10");
});

test("URL de opciones: ruta, busqueda, cursor y limite codificados", () => {
  assert.equal(optionsUrl("http://x", "c 1", "f/1"), "http://x/catalogs/c%201/fields/f%2F1/reference-options");
  assert.equal(optionsUrl("http://x", "c", "f", { q: "  ac me ", cursor: "ab=", limit: 20 }), "http://x/catalogs/c/fields/f/reference-options?q=ac+me&cursor=ab%3D&limit=20");
  assert.equal(optionsUrl("http://x", "c", "f", { q: "   " }), "http://x/catalogs/c/fields/f/reference-options");
});

test("errores del servidor: mensaje legible, nunca [object Object]", () => {
  assert.equal(referenceFailureMessage({ detail: { code: "REFERENCE_KEY_NOT_FOUND", message: "No existe esa llave." } }), "No existe esa llave.");
  assert.equal(referenceFailureMessage({ detail: "Texto" }), "Texto");
  assert.equal(referenceFailureMessage({ detail: [{ msg: "x" }] }, "Respaldo"), "Respaldo");
  assert.equal(referenceFailureMessage(null, "Respaldo"), "Respaldo");
  assert.equal(referenceFailureMessage({ detail: { code: "X" } }, "Respaldo"), "Respaldo");
  assert.equal(referenceFailureCode({ detail: { code: "REFERENCE_IN_USE", message: "m" } }), "REFERENCE_IN_USE");
  assert.equal(referenceFailureCode({ detail: "texto" }), null);
});

test("llave: declarada (true) y reservada (false) se distinguen; los candidatos son texto o entero normales", () => {
  const fields = [field("a", "A", "STRING", { clave_referencia: true }), field("b", "B", "INT64"), field("c", "C", "DATE"), field("d", "D", "STRING", { calculado: true }), field("e", "E", "STRING", { es_referencia: true }), field("f", "F", "STRING", { activo: false })];

  assert.equal(declaredKey(fields)?.campo_id, "a");
  assert.equal(reservedKey(fields), null);
  assert.equal(reservedKey([field("z", "Z", "STRING", { clave_referencia: false })])?.campo_id, "z");
  assert.deepEqual(keyCandidates(fields).map((item) => item.campo_id), ["a", "b"]);
  assert.deepEqual(presentationCandidates([...fields, field("g", "G", "IMAGEN")]).map((item) => item.campo_id), ["b", "c", "e"]);
});

test("borrador de campo de referencia: validaciones de UX y cuerpo del contrato v1", () => {
  const origin = [field("k", "CLAVE", "STRING", { clave_referencia: true }), field("n", "NOMBRE")];
  const draft = { nombre_campo: " cliente ", etiqueta: " Cliente ", obligatorio: true, origenId: "11111111-1111-4111-8111-111111111111", presentacionId: "n" };

  assert.deepEqual(validateReferenceDraft(draft, origin), {});
  assert.deepEqual(buildReferencePayload(draft, origin, 4), {
    nombre_campo: "cliente",
    etiqueta: "Cliente",
    obligatorio: true,
    orden: 4,
    referencia: { v: 1, catalogo_id: draft.origenId, campo_llave_id: "k", campo_presentacion_id: "n" },
  });

  // Sin llave en el origen: no hay cuerpo ni se puede continuar.
  assert.equal(buildReferencePayload(draft, [field("n", "NOMBRE")], 1), null);
  assert.ok(validateReferenceDraft(draft, [field("n", "NOMBRE")]).origenId);

  const empty = validateReferenceDraft({ nombre_campo: "1x", etiqueta: " ", obligatorio: false, origenId: "", presentacionId: "" }, null);

  assert.deepEqual(Object.keys(empty).sort(), ["etiqueta", "nombre_campo", "origenId", "presentacionId"]);
});

test("el cuerpo coincide con el contrato validado por el backend", () => {
  const keys = backend("services/reference_keys.py").match(/CONTRACT_KEYS = frozenset\(\{([^}]*)\}\)/);

  assert.ok(keys, "no se encontro CONTRACT_KEYS");

  const expected = [...keys[1].matchAll(/"(\w+)"/g)].map((m) => m[1]).sort();
  const draft = { nombre_campo: "a", etiqueta: "A", obligatorio: false, origenId: "o", presentacionId: "p" };
  const body = buildReferencePayload(draft, [field("k", "K", "STRING", { clave_referencia: true })], 1);

  assert.deepEqual(Object.keys(body.referencia).sort(), expected);
});

test("dependencias entrantes: se nombran solo las visibles; el resto, conteo", () => {
  const items = [
    { catalogo_id: "a", nombre: "Ventas", campo_id: "1", nombre_campo: "CLIENTE", activo: true },
    { catalogo_id: "b", nombre: "Secreto", campo_id: "2", nombre_campo: "X", activo: true },
  ];

  assert.deepEqual(incomingSummary(items, (id) => id === "a"), { named: ["Ventas (CLIENTE)"], hidden: 1 });
  assert.deepEqual(incomingSummary(items, () => false), { named: [], hidden: 2 });
});

// --- integracion (estructura del codigo) ---

test("el formulario de registros usa el selector de referencias y envia la llave con el nombre del campo", () => {
  const form = source("components/DynamicRecordForm.tsx");
  const select = source("components/ReferenceSelect.tsx");

  assert.match(form, /field\.es_referencia/);
  assert.match(form, /<ReferenceSelect/);
  assert.match(select, /<input type="hidden" name=\{name\} value=\{selected\.key\}/);
  assert.match(select, /role="combobox"/);
  assert.match(select, /role="listbox"/);
  assert.match(select, /Sin coincidencias/);
  assert.match(select, /Cargar más/);
});

test("la tabla muestra presentacion, llave y estado textual de la referencia", () => {
  const table = source("components/RecordsTable.tsx");

  assert.match(table, /referenceCellOf\(record, field\.nombre_campo\)/);
  assert.match(table, /<ReferenceStatusBadge/);
  assert.match(table, /by: "presentacion"/);
});

test("los filtros de un campo REFERENCIA piden valores y filtran por presentacion", () => {
  const header = source("components/ColumnHeaderFilter.tsx");

  assert.match(header, /by=presentacion/);
  assert.match(header, /column\.es_referencia === true/);
});

test("la configuracion solo aparece con la capacidad anunciada y para quien administra el catalogo", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");
  const index = page.indexOf("{referencesEnabled(schema) &&");

  assert.ok(index > 0);
  assert.match(page.slice(index, index + 260), /capability="MANAGE_CATALOG"/);
  assert.match(page.slice(index, index + 400), /<ReferenceDependencies/);
  assert.match(page, /keyAction: referencesEnabled\(schema\) \?/);
});

test("la llave se declara y retira desde la fila, con confirmacion, y el rechazo del servidor manda", () => {
  const button = source("components/ReferenceKeyButton.tsx");

  assert.match(button, /\/reference-key`/);
  assert.match(button, /method: "PUT"/);
  assert.match(button, /<ConfirmDialog[\s\S]*?onConfirm=\{\(\) => void save\(\)\}/);
  assert.match(button, /"Retirar llave" : "Declarar llave"/);
  assert.match(button, /referenceFailureMessage\(body\)/);
  assert.match(source("components/CatalogFieldsTable.tsx"), /canManageKey && field\.keyAction/);
  assert.match(source("components/ReferenceDependencies.tsx"), /\/references`/);
});

test("Referencia es un tipo de «Nuevo campo»: un solo campo, alta individual y solo con la funcion habilitada", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /references && rows\.length === 1 && selected\.kind === "normal" && selected\.tipo === REFERENCE_TYPE/);
  assert.match(source("components/ReferenceFieldSettings.tsx"), /\/fields`, \{[\s\S]*?referenceFailureMessage\(/);
  assert.match(source("components/CatalogFieldEditor.tsx"), /referenceAllowed && <option value=\{REFERENCE_TYPE\}>Referencia<\/option>/);
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/new/page.tsx"), /references=\{referencesEnabled\(schema\)\}/);
});

test("accion de llave por fila: un solo campo la conserva y no se puede sustituir", () => {
  const field = (campo_id, extra = {}) => ({ campo_id, tipo: "STRING", activo: true, ...extra });
  const options = { normalCatalog: true, historicCatalog: false };
  const free = [field("a"), field("b", { tipo: "DATE" }), field("c", { calculado: true }), field("d", { es_referencia: true })];

  assert.deepEqual(free.map((item) => keyActionOf(item, free, options)), ["candidate", null, null, null]);

  const declared = [field("a", { clave_referencia: true }), field("b")];
  assert.deepEqual(declared.map((item) => keyActionOf(item, declared, options)), ["declared", null]);

  const reserved = [field("a"), field("b", { clave_referencia: false })];
  assert.deepEqual(reserved.map((item) => keyActionOf(item, reserved, options)), [null, "reserved"]);

  const historic = [field("a"), field("b", { clave_negocio: true })];
  assert.deepEqual(historic.map((item) => keyActionOf(item, historic, { normalCatalog: true, historicCatalog: true })), [null, "candidate"]);
  assert.equal(keyActionOf(free[0], free, { normalCatalog: false, historicCatalog: false }), null);
});

test("el backend anuncia la capacidad solo con la funcion encendida y la marca de llave solo llega a administradores", () => {
  const routes = backend("routes/catalogs.py");
  const visibility = backend("services/visibility.py");

  assert.match(routes, /if reference_read\.enabled\(\):\s+response\.setdefault\("capabilities", \{\}\)\["reference_keys"\] = True/);

  const full = visibility.match(/FIELD_FULL = ([^\n]*)/)[1];
  const editor = visibility.match(/FIELD_EDITOR = ([^\n]*)/)[1];
  const viewer = visibility.match(/FIELD_VIEWER = ([^\n]*)/)[1];

  assert.match(full, /clave_referencia/);
  assert.doesNotMatch(editor + viewer, /clave_referencia|"referencia"/);
});

test("sin la capacidad no hay ningun elemento de referencias en las pantallas de datos", () => {
  // Las celdas, filtros y selector dependen de `es_referencia`, que solo existe con la funcion encendida.
  for (const path of ["components/RecordsTable.tsx", "components/DynamicRecordForm.tsx", "components/ColumnHeaderFilter.tsx"]) {
    const text = source(path);

    assert.match(text, /es_referencia/);
    assert.doesNotMatch(text, /reference_keys/);
  }
});

test("desactivar un catalogo referenciado muestra el mensaje del servidor y el conteo, nunca el objeto", () => {
  const button = source("components/DeactivateCatalogButton.tsx");

  assert.match(button, /referenceFailureMessage\(errorData/);
  assert.match(button, /REFERENCE_IN_USE/);
  assert.doesNotMatch(button, /errorData\?\.detail \|\|/);
});

test("etapa 5: los datos publicados de objetivos se informan solo como conteo y bloquean con el mismo aviso", () => {
  assert.equal(consumersNote(undefined), null);
  assert.equal(consumersNote([]), null);
  assert.equal(consumersNote([{ nombre: "objetivos", total: 0 }]), null);
  assert.equal(consumersNote([{ nombre: "objetivos", total: 1 }]), "1 dato publicado de objetivos depende de esta llave.");
  assert.equal(consumersNote([{ nombre: "objetivos", total: 2 }, { nombre: "otro", total: 3 }]), "5 datos publicados de objetivos, otro dependen de esta llave.");

  const panel = source("components/ReferenceDependencies.tsx");

  assert.match(panel, /consumidores/);
  assert.match(panel, /consumersNote\(consumers\)/);
});

test("QA etapa 6: un catalogo historico declara su llave (solo su clave de negocio); un catalogo de objetivos no", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.match(page, /normalCatalog: !isObjectivesCatalog\(schema\.catalog\), historicCatalog: historic/);
});

test("QA etapa 6: la importacion avisa que una columna de referencia lleva la llave del origen y el aviso de baja concuerda en numero", () => {
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/import/page.tsx"), /llave de otro catálogo/);
  assert.match(source("components/DeactivateCatalogButton.tsx"), /Lo referencia 1 campo/);
});
