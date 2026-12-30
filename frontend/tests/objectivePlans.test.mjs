// CAT-OBJETIVOS (F30/F32): reglas puras de la interfaz de planes y comprobaciones sobre el codigo (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  MSG_PUBLICATION_BLOCKED,
  blockActions,
  canCapture,
  cellView,
  configurationProblems,
  conflicts,
  emptyConfiguration,
  formatDecimal,
  fromPercent,
  generatePeriods,
  freshKey,
  nextKey,
  parseDecimal,
  plansUiEnabled,
  reconcile,
  toPercent,
  total,
  valueError,
  voidActions,
} from "../src/lib/objectivePlans.ts";

const integer = { key: "u", label: "Unidades", value_type: "entero", minimum: "0", maximum: null };
const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const block = { draft_version: 1, digest: "d", approved_by: "", capturers: ["ana"], correction_reason: "", reasons: {}, values: [{ key: {}, value: "1" }], published: [] };
const context = { capabilities: ["ver", "aprobar"], userId: "beto", closed: false, block, unsaved: false, conflicted: false, invalid: false, publicationEnabled: false, pendingDraft: false, missingCorrection: false };

test("los decimales se suman sin coma flotante", () => {
  assert.equal(total(["0.1", "0.2"]).value, "0.3");
  assert.equal(formatDecimal(parseDecimal("12345678901234567890.000000001")), "12345678901234567890.000000001");
});

test("ausencia no es cero", () => {
  assert.deepEqual(total(["0", undefined]), { value: "0", missing: 1, count: 2 });
  assert.equal(total([undefined, null]).value, null);
});

test("validacion por tipo y rango", () => {
  assert.equal(valueError(integer, "3"), null);
  assert.match(valueError(integer, "3.5"), /entero/);
  assert.match(valueError(integer, "-1"), /mínimo/);
  assert.match(valueError(integer, "1e3"), /número/);
  assert.equal(valueError({ ...integer, value_type: "decimal", minimum: null }, "-2.5"), null);
});

test("estado de celda: invalida, conflicto, modificada y retirar del borrador", () => {
  assert.equal(cellView(integer, "4", undefined, "x", false).state, "invalida");
  assert.equal(cellView(integer, "4", "5", "6", true).state, "conflicto");
  assert.equal(cellView(integer, "4", "5", undefined, false).state, "modificada");
  assert.equal(cellView(integer, "4", "4.0", undefined, false).state, "sin_cambios");
  assert.equal(cellView(integer, "4", "5", "", false).state, "sin_cambios");
  assert.equal(cellView(integer, undefined, undefined, "0", false).state, "modificada");
});

test("conflicto: solo las celdas que ambas sesiones cambiaron", () => {
  const found = conflicts(new Map([["a", "1"], ["b", "2"]]), new Map([["a", "0"], ["b", "0"]]), new Map([["a", "9"], ["b", "0"], ["c", "3"]]));

  assert.deepEqual([...found], [["a", "9"]]);
});

test("cuadre con tolerancia y bloque de referencia ausente", () => {
  const rule = { block: "a", against_block: "b", indicator: "u", tolerance: "2" };

  assert.equal(reconcile(rule, ["10"], []).state, "pendiente");
  assert.equal(reconcile(rule, ["10"], ["8"]).state, "cuadrado");
  assert.deepEqual([reconcile(rule, ["10"], ["5"]).state, reconcile(rule, ["5"], ["10"]).difference], ["diferencia", "-5"]);
});

test("hay una sola accion de guardar, que tambien publica", () => {
  assert.deepEqual(Object.keys(blockActions(context)), ["save"]);
  assert.equal(blockActions(context).save.visible, false);

  const editor = { ...context, capabilities: ["ver", "capturar", "publicar"] };

  assert.equal(blockActions({ ...editor, unsaved: true }).save.reason, null);
  assert.equal(blockActions({ ...editor, unsaved: true, invalid: true }).save.reason, "Corrige las celdas inválidas.");
  assert.equal(blockActions({ ...editor, unsaved: true, conflicted: true }).save.reason, "Revisa el conflicto antes de guardar.");
});

test("publicar y anular siguen bloqueados", () => {
  const editor = { ...context, capabilities: ["ver", "capturar", "publicar"], pendingDraft: true };

  assert.equal(blockActions(editor).save.reason, "No hay cambios sin guardar.");
  assert.equal(blockActions({ ...editor, publicationEnabled: true }).save.reason, null);
  assert.equal(voidActions(["anular"], false, false).void.reason, MSG_PUBLICATION_BLOCKED);
  assert.match(read("../src/lib/objectivePlanApi.ts"), /publicationEnabled: false,/);
});

test("un periodo cerrado exige el permiso de correccion", () => {
  assert.equal(canCapture(["capturar"], true), false);
  assert.equal(canCapture(["capturar", "corregir_cerrado"], true), true);
  assert.equal(voidActions(["anular"], true, true).void.visible, false);
  assert.equal("approve" in voidActions(["anular", "corregir_cerrado"], true, true), false);
  assert.equal(blockActions({ ...context, capabilities: ["capturar", "corregir_cerrado"], closed: true, unsaved: true, missingCorrection: true }).save.reason, "Escribe el motivo de la corrección.");
});

test("periodicidad: genera periodos sin traslapes", () => {
  assert.deepEqual(generatePeriods("mensual", "2030-02", 2, "1").map(({ key, start, end }) => [key, start, end]), [
    ["2030-02", "2030-02-01", "2030-02-28"],
    ["2030-03", "2030-03-01", "2030-03-31"],
  ]);
  assert.deepEqual(generatePeriods("trimestral", "2030-11", 2, "1").map((item) => [item.key, item.end]), [["2030-T4", "2030-12-31"], ["2031-T1", "2031-03-31"]]);
  assert.deepEqual(generatePeriods("mensual", "", 2, "1"), []);
});

test("configuracion: problemas y porcentaje", () => {
  const base = emptyConfiguration();
  const valid = {
    ...base,
    dimensions: [{ key: "dim1", label: "Sucursal", catalog_id: "c", label_field_id: "f" }],
    indicators: [{ ...integer }],
    blocks: [{ key: "a", label: "A", indicators: ["u"] }, { key: "b", label: "B", indicators: ["u"] }],
    periods: generatePeriods("mensual", "2030-01", 2, "1"),
    reconciliations: [{ block: "a", against_block: "b", indicator: "u", tolerance: "0" }],
  };

  assert.deepEqual(configurationProblems("Plan", "int_objetivos", valid), []);
  assert.equal(configurationProblems("", "", base).length > 3, true);
  assert.match(configurationProblems("Plan", "d", { ...valid, periods: [valid.periods[0], { ...valid.periods[0], key: "x" }] }).join(), /compartir fechas/);
  assert.match(configurationProblems("Plan", "d", { ...valid, calendar_timezone: "Luna/Base" }).join(), /zona horaria/);
  assert.equal(toPercent("0.5"), "50");
  assert.equal(fromPercent("12.5"), "0.125");
  assert.equal(nextKey("dim", ["dim1", "dim3"]), "dim4");
});

test("apagado por omision y sin dobles en el producto", () => {
  assert.equal(plansUiEnabled(), false);

  for (const path of ["../src/lib/objectivePlanApi.ts", "../src/components/objectives/PlanPages.tsx", "../src/components/objectives/PlanWorkspace.tsx", "../src/components/objectives/PlanConfigForm.tsx"]) {
    assert.doesNotMatch(read(path), /from "[^"]*(tests\/|objectivePlanDouble|harness)/);
  }

  assert.match(read("../src/components/NewCatalogForm.tsx"), /plansUiEnabled\(\) && effectiveType === "objetivos"/);
});

test("las personas salen de la ruta de planes, no de la de roles", () => {
  const api = read("../src/lib/objectivePlanApi.ts");

  assert.match(api, /\/objective-plans\/people\?organizacion_id=/);
  assert.doesNotMatch(api, /\/users\/organizations/);
});

test("un bloque o indicador nuevo nunca repite una clave anterior", () => {
  const keys = new Set(Array.from({ length: 50 }, () => freshKey("bloque")));

  assert.equal(keys.size, 50);
  assert.match(freshKey("ind"), /^ind_[0-9a-f]{12}$/);
});
