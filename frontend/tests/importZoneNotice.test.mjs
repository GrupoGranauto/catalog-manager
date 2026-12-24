// MOT-03: zona de origen de las fechas y horas sin desfase: se dice cual se aplico y se pide solo con su codigo, sin preseleccion.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { columnsUseInstant, isSourceZoneRequired, mappingUsesInstant, SOURCE_ZONES } from "../src/lib/importZone.ts";
import { parseApiError } from "../src/lib/accessAdmin.ts";
import { parseTemporalFailure } from "../src/lib/temporalErrors.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const { ValidationSummary } = await loadTsx("@/components/ImportPreview");
const { default: ImportZoneField } = await loadTsx("@/components/ImportZoneField");

const validation = {
  bloqueado: false, registros_a_insertar: 2, registros_a_actualizar: 0, duplicados_omitidos: 0, filas_omitidas: 0, duplicados: [], errores: [],
};
const summary = (extra) => renderToStaticMarkup(createElement(ValidationSummary, { validation: { ...validation, ...extra } }));

// El mensaje real del servidor con su sufijo mas largo.
const MESSAGE = "No se importó nada: hay fechas y horas sin zona horaria. Elige la zona de origen de esos datos, o escribe cada una con su desfase (por ejemplo -07:00, o Z si es UTC). Primera: fila 100000; en total 1000000.";
const BODY = { detail: { code: "IMPORT_SOURCE_ZONE_REQUIRED", message: MESSAGE } };

test("la petición de zona se ve en pantalla en las dos importaciones", () => {
  assert.equal(parseTemporalFailure(400, BODY, "No se pudo revisar el archivo").message, MESSAGE);
  assert.equal(parseApiError(400, BODY, "No se pudo leer el archivo").message, MESSAGE);
});

test("solo el código estable abre el selector", () => {
  assert.ok(isSourceZoneRequired(BODY));

  for (const body of [null, {}, { detail: MESSAGE }, { detail: { code: "TEMPORAL_INPUT_INVALID" } }, { detail: [] }]) {
    assert.ok(!isSourceZoneRequired(body));
  }
});

test("el selector ofrece Hermosillo o UTC sin preselección", () => {
  const markup = renderToStaticMarkup(createElement(ImportZoneField, { value: "", onChange: () => {} }));

  assert.deepEqual(SOURCE_ZONES.map((zone) => zone.value), ["America/Hermosillo", "UTC"]);
  assert.match(markup, /<option value="" disabled="" selected="">Seleccionar zona de origen<\/option>/);
  assert.match(markup, /aria-required="true"/);
  assert.ok(!/<(button|input)\b/.test(markup));
});

test("la revisión dice en qué zona se leen las horas sin desfase", () => {
  assert.ok(summary({ zona_origen: { zona: "UTC", origen: "declarada" } }).includes("se leen como UTC."));
  assert.ok(summary({ zona_origen: { zona: "America/Hermosillo", origen: "archivo" } }).includes("se leen como Hermosillo (UTC-7), según indica el archivo."));
  assert.ok(!summary({}).includes("sin desfase"));
});

test("ambos formularios envían la zona y la borran al cambiar de archivo", () => {
  for (const file of ["../src/components/ImportRecordsForm.tsx", "../src/components/NewCatalogForm.tsx"]) {
    const source = readFileSync(new URL(file, import.meta.url), "utf8");

    assert.match(source, /append\("zona_origen", /, file);
    assert.match(source, /setZoneNeeded\(false\);\s+setSourceZone\(""\);/, file);
    assert.match(source, /zoneRequired && !sourceZone/, file);
    assert.match(source, /\{zoneRequired && \(/, file);
  }
});

test("el selector solo hace falta si hay una columna de fecha y hora en uso", () => {
  const fields = [{ nombre_campo: "NOMBRE", tipo: "STRING" }, { nombre_campo: "VISTO", tipo: "TIMESTAMP" }];

  assert.equal(mappingUsesInstant(fields, { NOMBRE: 0, VISTO: 1 }), true);
  assert.equal(mappingUsesInstant(fields, { NOMBRE: 0, VISTO: null }), false);
  assert.equal(mappingUsesInstant(undefined, {}), true);
  assert.equal(columnsUseInstant([{ tipo: "TIMESTAMP", incluir: true }]), true);
  assert.equal(columnsUseInstant([{ tipo: "TIMESTAMP", incluir: false }, { tipo: "DATETIME", incluir: true }]), false);
  assert.equal(columnsUseInstant(null), true);
});
