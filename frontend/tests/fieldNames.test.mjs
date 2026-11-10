// Nombres de campos nuevos: la regla del frontend frente a la del backend (A-29) (`npm test`).
// El backend es la fuente de verdad. Estas pruebas leen su codigo y comparan, para detectar si la expresion, las palabras reservadas o los mensajes divergen.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  BIGQUERY_PSEUDOCOLUMNS,
  FIELD_NAME_MAX_LENGTH,
  FIELD_NAME_SOURCE,
  INTERNAL_COLUMNS,
  MSG_NAME_CHARS,
  MSG_NAME_LENGTH,
  MSG_NAME_REQUIRED,
  MSG_NAME_RESERVED,
  MSG_NAME_SPACES,
  MSG_NAME_START,
  canonicalName,
  isReservedName,
  mapServerError,
  nameProblem,
} from "../src/lib/fieldNames.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const backend = (path) => read(new URL(`../../backend/app/${path}`, import.meta.url));

const identifiers = backend("utils/sql_identifiers.py");
const catalogService = backend("services/catalog_service.py");

const tupleOf = (name) => [...identifiers.match(new RegExp(`${name} = \\(([\\s\\S]*?)\\)\\n`))[1].matchAll(/"([^"]+)"/g)].map((match) => match[1].toUpperCase());

test("la expresion del nombre es la misma que FIELD_NAME del backend", () => {
  const backendSource = identifiers.match(/FIELD_NAME = re\.compile\(r"([^"]+)"/)[1];

  assert.equal(FIELD_NAME_SOURCE, backendSource);
  assert.equal(FIELD_NAME_MAX_LENGTH, 64);
});

test("los nombres reservados son los mismos que los del backend (columnas internas y pseudocolumnas de BigQuery)", () => {
  assert.deepEqual([...INTERNAL_COLUMNS].sort(), tupleOf("INTERNAL_COLUMNS").sort());
  assert.deepEqual([...BIGQUERY_PSEUDOCOLUMNS].sort(), tupleOf("BIGQUERY_PSEUDOCOLUMNS").sort());
});

test("la comparacion de reservados y duplicados no distingue mayusculas ni espacios en los extremos", () => {
  assert.equal(isReservedName("registro_id"), true);
  assert.equal(isReservedName("  Registro_Id "), true);
  assert.equal(isReservedName("REGISTRO_ID2"), false);
  assert.equal(canonicalName(" apv_Id "), "APV_ID");
});

// Misma decision que el backend: aceptado = cumple la expresion (fullmatch) y no es reservado.
const backendAccepts = (value) => new RegExp(`^(?:${FIELD_NAME_SOURCE})$`).test(value) && !isReservedName(value);

test("acepta y rechaza lo mismo que el backend con una muestra amplia de nombres", () => {
  const samples = [
    "APV", "apv_id", "A", "a1_b2", "NUM_EMPLEADO", "X".repeat(64), "X".repeat(65), "1ABC", "_X", "APV ID", "APV-ID", "ñandu", "CAMPO$", "campo.punto", "campo/ruta",
    "REGISTRO_ID", "registro_id", "Fecha_Creacion", "FECHA_ACTUALIZACION", "creado_por", "ACTUALIZADO_POR", "_PARTITIONTIME", "SELECT", "FROM", "a'b", 'a"b', "a`b",
    "a\nb", "a\tb", "ÁRBOL", "emoji😀",
  ];

  for (const value of samples) {
    assert.equal(nameProblem(value) === null, backendAccepts(value.trim()), JSON.stringify(value));
  }
});

test("las palabras clave de SQL no se rechazan (como el backend: se citan siempre)", () => {
  for (const value of ["SELECT", "FROM", "GROUP", "ORDER"]) {
    assert.equal(nameProblem(value), null, value);
  }
});

test("el nombre se evalua sin espacios en los extremos (es lo que se envia)", () => {
  assert.equal(nameProblem("  APV  "), null);
  assert.equal(nameProblem("   "), MSG_NAME_REQUIRED);
  assert.equal(nameProblem(""), MSG_NAME_REQUIRED);
});

test("cada formato invalido tiene un mensaje claro", () => {
  assert.equal(nameProblem("APV ID"), MSG_NAME_SPACES);
  assert.equal(nameProblem("APV\tID"), MSG_NAME_SPACES);
  assert.equal(nameProblem("1ABC"), MSG_NAME_START);
  assert.equal(nameProblem("_ABC"), MSG_NAME_START);
  assert.equal(nameProblem("-ABC"), MSG_NAME_START);
  assert.equal(nameProblem("A".repeat(65)), MSG_NAME_LENGTH);
  assert.equal(nameProblem("A".repeat(64)), null);
  assert.equal(nameProblem("APV-ID"), MSG_NAME_CHARS);
  assert.equal(nameProblem("ñandu"), MSG_NAME_CHARS);
  assert.equal(nameProblem("CAMPO$"), MSG_NAME_CHARS);
  assert.equal(nameProblem("REGISTRO_ID"), MSG_NAME_RESERVED);
  assert.equal(nameProblem("fecha_creacion"), MSG_NAME_RESERVED);
});

// --- errores del backend -------------------------------------------------------------------------------------------------

const messageOf = (name, source = identifiers) => source.match(new RegExp(`${name} = (?:\\(\\s*)?"([^"]+)"`))[1];

test("los mensajes reales del backend se asocian al nombre (se leen del codigo del backend)", () => {
  const invalid = messageOf("MSG_INVALID_FIELD");
  const reserved = messageOf("MSG_RESERVED_FIELD");
  const clash = messageOf("MSG_TYPE_CLASH", catalogService);

  for (const detail of [invalid, reserved, clash]) {
    assert.deepEqual(mapServerError(400, detail), { error: detail, errorField: "nombre" }, detail);
    assert.deepEqual(mapServerError(409, detail), { error: detail, errorField: "nombre" }, detail);
  }

  // El texto del duplicado y el de la columna fisica de un calculado se construyen en el servicio: se comprueba que siguen existiendo tal cual.
  assert.ok(catalogService.includes("Ya existe un campo con el nombre '{field_name}' en este catalogo"));
  assert.ok(catalogService.includes("La tabla fisica ya tiene una columna con ese nombre: elija otro nombre para el campo calculado."));
  assert.equal(mapServerError(409, "Ya existe un campo con el nombre 'APV' en este catalogo").errorField, "nombre");
  assert.equal(mapServerError(409, "La tabla fisica ya tiene una columna con ese nombre: elija otro nombre para el campo calculado.").errorField, "nombre");
});

test("el tipo no soportado se asocia al tipo y lo demas queda como error general", () => {
  assert.equal(mapServerError(400, "Tipo no soportado: RARO").errorField, "tipo");
  assert.ok(catalogService.includes('detail=f"Tipo no soportado: {field_type}"'));
  assert.deepEqual(mapServerError(409, "Ya existe un campo con el orden 3 en este catalogo"), { error: "Ya existe un campo con el orden 3 en este catalogo" });
  assert.deepEqual(mapServerError(400, "El tipo de un campo calculado lo determina su formula (INT64), no puede ser STRING."), {
    error: "El tipo de un campo calculado lo determina su formula (INT64), no puede ser STRING.",
  });
});

test("solo se asocian los 400 y 409: otro codigo conserva el mensaje sin asociarlo", () => {
  const detail = "El nombre del campo está reservado.";

  assert.deepEqual(mapServerError(500, detail), { error: detail });
  assert.deepEqual(mapServerError(403, detail), { error: detail });
  assert.deepEqual(mapServerError(undefined, detail), { error: detail });
});
