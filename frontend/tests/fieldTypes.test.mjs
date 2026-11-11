// Tipos de campo: espejo del backend y bloqueo del tipo una vez creada la columna fisica (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { FIELD_TYPES, MSG_TYPE_LOCKED, MSG_TYPE_REPAIR, SQL_TYPE_OF, typeLockOf, typeToSend, typesCompatibleWith } from "../src/lib/fieldTypes.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));
const backend = (path) => read(new URL(`../../backend/app/${path}`, import.meta.url));

const status = (physical = [], mismatches = []) => ({ physical_fields: physical, type_mismatches: mismatches });

test("los tipos y su tipo fisico son los del backend (SQL_TYPES)", () => {
  const block = backend("utils/sql_identifiers.py").match(/SQL_TYPES = \{([\s\S]*?)\n\}/)[1];
  const pairs = Object.fromEntries([...block.matchAll(/"([A-Z0-9]+)":\s*"([A-Z0-9]+)"/g)].map((m) => [m[1], m[2]]));

  assert.deepEqual(SQL_TYPE_OF, pairs);
  assert.deepEqual([...FIELD_TYPES].sort(), Object.keys(pairs).sort());
});

test("sin tabla o sin columna fisica el tipo es editable", () => {
  assert.deepEqual(typeLockOf("EDAD", null), { lock: "free", actual: null });
  assert.deepEqual(typeLockOf("EDAD", status([])), { lock: "free", actual: null });
  assert.deepEqual(typeLockOf("EDAD", status(["OTRO"])), { lock: "free", actual: null });
});

test("con columna fisica que coincide el tipo queda bloqueado (la comparacion de nombres no distingue mayusculas)", () => {
  assert.deepEqual(typeLockOf("EDAD", status(["EDAD"])), { lock: "locked", actual: null });
  assert.deepEqual(typeLockOf("edad", status(["EDAD"])), { lock: "locked", actual: null });
});

test("con columna fisica de otro tipo solo se puede reparar hacia un tipo compatible con la columna", () => {
  const lock = typeLockOf("EDAD", status(["EDAD"], [{ field: "EDAD", expected: "INT64", actual: "STRING" }]));

  assert.deepEqual(lock, { lock: "repair", actual: "STRING" });
  assert.deepEqual(typesCompatibleWith("STRING"), ["STRING", "IMAGEN"]);
  assert.deepEqual(typesCompatibleWith("INT64"), ["INT64"]);
  assert.deepEqual(typesCompatibleWith("TIMESTAMP"), ["TIMESTAMP"]);
});

test("con el tipo bloqueado siempre se envia el actual (un select deshabilitado no viaja en el formulario)", () => {
  assert.equal(typeToSend("locked", "int64", null), "INT64");
  assert.equal(typeToSend("locked", "INT64", "STRING"), "INT64");          // aunque alguien manipule el DOM
  assert.equal(typeToSend("free", "INT64", "DATE"), "DATE");
  assert.equal(typeToSend("repair", "INT64", "STRING"), "STRING");
});

test("el formulario de edicion muestra el tipo de solo lectura con la explicacion", () => {
  const code = source("components/EditCatalogFieldForm.tsx");

  assert.match(code, /disabled=\{typeLock === "locked" \|\| locked\}/);
  assert.match(code, /typeLock === "locked"\s*\? MSG_TYPE_LOCKED\s*: typeLock === "repair"\s*\? MSG_TYPE_REPAIR/);
  assert.match(source("lib/fieldEdit.ts"), /typeToSend\(input\.typeLock, input\.currentTipo, input\.selectedTipo\)/);
  assert.match(code, /typesCompatibleWith\(physicalType\)/);
  assert.doesNotMatch(code, /no altera la columna ya creada/);                // el aviso antiguo permitia metadata != BigQuery
  assert.equal(MSG_TYPE_LOCKED, "El tipo de dato no puede modificarse después de crear la tabla física.");
  assert.match(MSG_TYPE_REPAIR, /columna física/);
});

test("el mensaje de bloqueo es el mismo texto que responde el backend", () => {
  assert.ok(backend("services/catalog_service.py").includes(`MSG_TYPE_LOCKED = "${MSG_TYPE_LOCKED}"`));
});

test("la pagina de editar campo consulta table-status, calcula el bloqueo y deja a VIEWER/EDITOR fuera", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/[campoId]/edit/page.tsx");

  assert.match(page, /await getTableStatus\(catalogId\)/);
  assert.match(page, /\/Error API: 403\/\.test\(error\.message\)/);
  assert.match(page, /<FieldsAccessDenied/);
  assert.match(page, /typeLockOf\(field\.nombre_campo, status\)/);
  assert.ok(page.indexOf("getTableStatus(catalogId)") < page.indexOf("schema.fields.find"));
});

test("la pagina de nuevo campo tambien deja a VIEWER y EDITOR fuera", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/new/page.tsx");

  assert.match(page, /await getTableStatus\(catalogId\)/);
  assert.match(page, /\/Error API: 403\/\.test\(error\.message\)/);
  assert.match(page, /<FieldsAccessDenied/);
});