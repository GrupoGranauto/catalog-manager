// UX-OBJETIVOS (`npm test`): vista de consulta de lo publicado. Datos inventados.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

const { buildTable, columnTotal, defaultPeriod, matches, memberOptions, snapshotLabel } = await loadTsx("@/lib/objectiveView");

const configuration = {
  blocks: [{ key: "b1", label: "Ventas", indicators: ["ventas", "avance"] }],
  indicators: [{ key: "ventas", label: "Ventas", value_type: "entero" }, { key: "avance", label: "Avance", value_type: "porcentaje" }],
};
const cell = (member, label, indicator, value, indicatorLabel = null) => ({ members: [member], memberLabels: [label], indicator, indicatorLabel, value });

test("filas y columnas salen de lo publicado, con los nombres congelados", () => {
  const table = buildTable(configuration, "b1", [cell("2", "Sur", "ventas", "0", "Ventas de entonces"), cell("1", "Norte", "ventas", "5.000000000"), cell("1", "Norte", "avance", "40")]);

  assert.deepEqual(table.columns.map((column) => [column.label, column.additive]), [["Ventas de entonces", true], ["Avance", false]]);
  assert.deepEqual(table.rows.map((row) => [row.labels[0], row.values.ventas, row.values.avance]), [["Norte", "5", "40"], ["Sur", "0", undefined]]);
});

test("se suman cantidades, nunca porcentajes; un cero es un valor y un hueco no", () => {
  const table = buildTable(configuration, "b1", [cell("1", "Norte", "ventas", "5"), cell("2", "Sur", "avance", "10"), cell("3", "Este", "ventas", "0")]);

  assert.deepEqual(columnTotal(table.rows, table.columns[0]), { value: "5", missing: 1, count: 3 });
  assert.equal(columnTotal(table.rows, table.columns[1]), null);
});

test("filtros por dimension", () => {
  const rows = [{ members: ["1"], labels: ["Norte"] }, { members: ["2"], labels: ["Este"] }];

  assert.deepEqual(memberOptions(rows, 0).map((option) => option.label), ["Este", "Norte"]);
  assert.equal(matches(["1"], [""]), true);
  assert.equal(matches(["1"], ["2"]), false);
});

test("el periodo por omision es el ultimo que ya empezo del calendario del plan", () => {
  const periods = [{ key: "CIERRE", start: "2026-12-31", end: "2026-12-31" }, { key: "S1", start: "2026-12-01", end: "2026-12-06" }, { key: "S2", start: "2026-12-07", end: "2026-12-13" }];

  assert.equal(defaultPeriod(periods, "2026-12-08"), "S2");
  assert.equal(defaultPeriod(periods, "2026-11-01"), "S1");
  assert.equal(defaultPeriod([], "2026-11-01"), "");
});

test("el nombre del historial sale de la instantanea y una ilegible no rompe", () => {
  assert.equal(snapshotLabel('{"presentacion":"Norte"}'), "Norte");
  assert.equal(snapshotLabel("x"), null);
  assert.equal(snapshotLabel(null), null);
});

test("la tabla muestra «—» sin publicar y el total solo de cantidades", async () => {
  const { default: ObjectivesTable } = await loadTsx("@/components/objectives/ObjectivesTable");
  const table = buildTable(configuration, "b1", [cell("1", "Norte", "ventas", "5"), cell("2", "Sur", "avance", "10")]);
  const html = renderToStaticMarkup(createElement(ObjectivesTable, { dimensions: ["Punto"], columns: table.columns, rows: table.rows, filtered: false }));

  assert.match(html, />—</);
  assert.match(html, />Total</);
  assert.match(html, /Incompleto: falta 1/);
});

test("la vista es de solo lectura, no usa borradores y la pagina solo la monta con su pestaña activa", () => {
  const view = readFileSync(new URL("../src/components/objectives/ObjectivesView.tsx", import.meta.url), "utf8");
  const page = readFileSync(new URL("../src/app/organizations/[organizationId]/page.tsx", import.meta.url), "utf8");

  assert.doesNotMatch(view, /saveDraft|approve|publish\(|voidCell|reopen|block\.values/);
  assert.match(page, /<OrganizationTabPanel id="objectives" lazy>/);
});

test("estado del periodo y acciones segun las capacidades", async () => {
  const { periodStatus, planActions } = await loadTsx("@/lib/objectiveView");
  const period = { key: "S", start: "2026-12-07", end: "2026-12-13" };

  assert.equal(periodStatus({ ...period, closed: true }, "2026-12-08"), "Cerrado");
  assert.equal(periodStatus(period, "2026-12-01"), "Por iniciar");
  assert.equal(periodStatus(period, "2026-12-08"), "En curso");
  assert.deepEqual(planActions(["ver"]), { open: null, configure: false });
  assert.deepEqual(planActions(["ver", "aprobar"]), { open: "Abrir plan", configure: false });
  assert.deepEqual(planActions(["ver", "capturar", "configurar"]), { open: "Capturar objetivos", configure: true });
});
