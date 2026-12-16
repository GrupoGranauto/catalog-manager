// Gestion de registros: filtro de estado (conservar bajas) y cuerpo de creacion (conservar bajas / historico automatico). Evidencia: UNIT TEST.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

import { buildCreateCatalogPayload } from "../src/lib/catalogType.ts";
import { isInactiveRecord, recordStateParam } from "../src/lib/catalogVigencia.ts";

const base = { organizationId: "o", nombre: "n", descripcion: "", tablaBigquery: "t", type: "normal", permiteImagenes: false, campoNombreImagen: null, carpetaImagenes: "" };

test("el alta de un historico automatico no exige la fecha efectiva que no se muestra", async () => {
  const source = await readFile(new URL("../src/components/DynamicRecordForm.tsx", import.meta.url), "utf8");

  assert.match(source, /if \(historic && !autoStartField && mode === "create"\) \{\s*setDateTouched\(true\)/);
});

test("el filtro de columna pide los valores del mismo estado que la lista", async () => {
  const filter = await readFile(new URL("../src/components/ColumnHeaderFilter.tsx", import.meta.url), "utf8");
  const table = await readFile(new URL("../src/components/RecordsTable.tsx", import.meta.url), "utf8");

  assert.match(filter, /estado \? `&estado=\$\{estado\}` : ""/);
  assert.match(filter, /\[catalogId, column\.nombre_campo, tipo, reference, estado, vigencia\]/);
  assert.match(table, /<ColumnHeaderFilter\s+estado=\{estadoParam\}/);
});

test("estado: solo viaja con conservacion de bajas y fuera del valor por omision", () => {
  assert.equal(recordStateParam(true, "activos"), null);
  assert.equal(recordStateParam(true, "inactivos"), "inactivos");
  assert.equal(recordStateParam(true, "todos"), "todos");
  assert.equal(recordStateParam(false, "todos"), null);
});

test("solo `_activo = false` es inactivo (NULL o ausente = activo)", () => {
  assert.equal(isInactiveRecord({ _activo: false }), true);
  for (const record of [{ _activo: true }, { _activo: null }, {}]) assert.equal(isInactiveRecord(record), false);
});

test("creacion: sin las opciones nuevas el cuerpo es el de siempre", () => {
  const payload = buildCreateCatalogPayload({ ...base, conservaBajas: false, historicoAuto: { campoFechaInicio: "", campoDisparador: "" } });

  assert.deepEqual(Object.keys(payload).filter((key) => key === "conserva_bajas" || key === "historico_auto"), []);
});

test("creacion: conservar bajas solo en normal con vigencia actual; historico automatico solo en historico con ambos nombres", () => {
  const auto = { campoFechaInicio: "fecha_alta", campoDisparador: "puesto" };

  assert.equal(buildCreateCatalogPayload({ ...base, conservaBajas: true }).conserva_bajas, true);
  assert.equal("conserva_bajas" in buildCreateCatalogPayload({ ...base, conservaBajas: true, modoVigencia: "historico" }), false);
  assert.equal("conserva_bajas" in buildCreateCatalogPayload({ ...base, type: "objetivos", conservaBajas: true }), false);
  assert.equal("historico_auto" in buildCreateCatalogPayload({ ...base, historicoAuto: auto }), false);
  assert.deepEqual(buildCreateCatalogPayload({ ...base, modoVigencia: "historico", historicoAuto: auto }).historico_auto, { campo_fecha_inicio: "fecha_alta", campo_disparador: "puesto" });
});
