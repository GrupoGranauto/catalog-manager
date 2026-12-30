// CAT-OBJETIVOS V1.1: lo que el adaptador envia de verdad. Cada peticion se compara con backend/tests/fixtures/objective_plan_ui_requests.json, que
// backend/tests/test_objective_plan_contract.py reproduce contra las rutas reales. Sin red: authFetch es un doble. Para regenerar tras un cambio deliberado: UPDATE_CONTRACT=1 npm test.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import ts from "typescript";

const FIXTURE = fileURLToPath(new URL("../../backend/tests/fixtures/objective_plan_ui_requests.json", import.meta.url));
const OUT = fileURLToPath(new URL("../node_modules/.cache/ui-tests/", import.meta.url));

async function loadAdapter() {
  const source = readFileSync(fileURLToPath(new URL("../src/lib/objectivePlanApi.ts", import.meta.url)), "utf8");
  const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } });
  const code = outputText.replace('"@/lib/authFetch"', '"./contract-authFetch.mjs"');

  mkdirSync(OUT, { recursive: true });
  writeFileSync(`${OUT}contract-authFetch.mjs`, "export const authFetch = (url, init) => globalThis.__planFetch(url, init);\n");
  writeFileSync(`${OUT}contract-objectivePlanApi.mjs`, code);

  return import(pathToFileURL(`${OUT}contract-objectivePlanApi.mjs`).href);
}

const respond = (status, data) => ({ ok: status < 400, status, json: async () => data });

const configuration = {
  version: 1, calendar_version: "natural-1", calendar_timezone: "America/Hermosillo", approvers: [], reconciliations: [], variation_warning: "0.5",
  dimensions: [{ key: "sucursal", label: "Sucursal demo", catalog_id: "c1", label_field_id: "campo-nombre" }],
  indicators: [{ key: "unidades", label: "Unidades", value_type: "entero", minimum: "0", maximum: null }],
  blocks: [{ key: "sucursal", label: "Por sucursal", indicators: ["unidades"] }],
  periods: [{ key: "2030-01", start: "2030-01-01", end: "2030-01-31", calendar_version: "natural-1" }],
};
const cell = { period: "2030-01", block: "sucursal", members: ["centro"], indicator: "unidades" };
const at = ["PLAN", "2030-01", "sucursal"];

const CALLS = {
  destinations: ["orgA"],
  catalogs: ["orgA"],
  catalogFields: ["c1"],
  people: ["orgA"],
  calendarTable: ["orgA"],
  saveCalendarTable: ["orgA", "otro-proyecto.calendarios.dias"],
  calendarPeriods: ["orgA", "2027-01", 2, "semanas"],
  create: ["orgA", "Plan nuevo", "catalog_manager_objetivos_qa", configuration],
  detail: ["PLAN"],
  reconfigure: ["PLAN", { ...configuration, version: 2 }],
  setPermissions: ["orgA", "u-editor", "PLAN", ["capturar", "publicar", "anular"]],
  block: at,
  checks: at,
  pending: ["PLAN"],
  history: at,
  saveDraft: [...at, { base_version: 0, changes: [{ members: ["centro"], indicator: "unidades", value: "12" }], correction_reason: null, reasons: null }, "clave-0"],
  planUsers: ["PLAN"],
  approve: [...at, 1, "DIGEST".padEnd(64, "0")],
  publish: [...at, "clave-1", 1, "DIGEST".padEnd(64, "0")],
  approveReopen: ["PLAN", "2030-01", "motivo de reapertura"],
  reopen: ["PLAN", "2030-01", "motivo de reapertura"],
  approveVoid: ["PLAN", cell, "motivo de anulacion"],
  voidCell: ["PLAN", cell, "motivo de anulacion", "clave-2"],
  members: ["PLAN", configuration.dimensions[0]],
};

test("el adaptador envia lo que dice el contrato compartido con el backend", async () => {
  const { objectivePlansApi } = await loadAdapter();
  const sent = {};

  assert.deepEqual(Object.keys(CALLS).sort(), Object.keys(objectivePlansApi).filter((key) => typeof objectivePlansApi[key] === "function").sort());

  for (const [name, args] of Object.entries(CALLS)) {
    globalThis.__planFetch = async (url, init) => {
      const { pathname, search } = new URL(url);

      sent[name] = { method: init.method, path: pathname + search, headers: init.headers, body: init.body === undefined ? null : JSON.parse(init.body) };

      return respond(200, name === "catalogs" ? { data: [] } : name === "catalogFields" ? { fields: [] } : name === "people" ? [] : {});
    };

    await objectivePlansApi[name](...args);
  }

  if (process.env.UPDATE_CONTRACT) writeFileSync(FIXTURE, `${JSON.stringify(sent, null, 2)}\n`);

  assert.deepEqual(sent, JSON.parse(readFileSync(FIXTURE, "utf8")));
});

test("el mensaje del servicio llega a quien mira la pantalla; sin lista de llaves falla cerrada", async () => {
  const { objectivePlansApi, PlanApiError } = await loadAdapter();

  for (const [status, code] of [[404, "OBJECTIVE_PLANS_DISABLED"], [409, "PLAN_DRAFT_CONFLICT"], [428, "PLAN_IDEMPOTENCY_REQUIRED"], [409, "PLAN_PUBLICATION_BLOCKED"]]) {
    globalThis.__planFetch = async () => respond(status, { detail: { code, message: `mensaje ${code}` } });

    await assert.rejects(objectivePlansApi.detail("PLAN"), (error) => error instanceof PlanApiError && error.status === status && error.code === code && error.message === `mensaje ${code}`);
  }

  globalThis.__planFetch = async () => respond(409, { detail: { code: "PLAN_DIMENSIONS_UNAVAILABLE", message: "sin llaves" } });
  await assert.rejects(objectivePlansApi.members("PLAN", configuration.dimensions[0]), (error) => error.code === "PLAN_DIMENSIONS_UNAVAILABLE");
});
