// MOT-03: America/Hermosillo en pantallas. Un TIMESTAMP es un instante (UTC al guardar) y se MUESTRA en hora de Hermosillo (UTC-7 fijo); DATE y DATETIME son civiles y no se convierten.
// Datos sinteticos; solo presentacion: el valor que viaja al backend no cambia (eso lo cubre formIntegrity).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { dateTimeLabel } from "../src/lib/dashboard.ts";
import { formatInstant, formatInstantLocale, instantDay, instantMs } from "../src/lib/hermosillo.ts";
import { inputText } from "../src/lib/recordIntegrity.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");
const { displayValue } = await loadTsx("@/lib/temporalValues");

test("un instante se muestra en hora de Hermosillo, venga como venga la zona", () => {
  for (const [value, shown] of [
    ["2026-01-31T21:30:00+00:00", "2026-01-31 14:30:00"],
    ["2026-01-31T21:30:00Z", "2026-01-31 14:30:00"],
    ["2026-01-31 21:30:00+00:00", "2026-01-31 14:30:00"],
    ["2026-01-31T14:30:00-07:00", "2026-01-31 14:30:00"],
    ["2026-01-31T16:30:00-05:00", "2026-01-31 14:30:00"],
    ["2026-01-31T21:30:00", "2026-01-31 14:30:00"], // sin zona: UTC (asi lo interpreta BigQuery)
    ["2026-01-31T21:30:00.123456+00:00", "2026-01-31 14:30:00"], // la fraccion no se muestra
    ["2026-07-15T12:00:00+00:00", "2026-07-15 05:00:00"], // sin horario de verano
    ["2026-01-01T03:00:00+00:00", "2025-12-31 20:00:00"], // cruza el dia y el ano
  ]) {
    assert.equal(formatInstant(value), shown, value);
  }
});

test("el dia de un instante es el de Hermosillo (fronteras)", () => {
  assert.equal(instantDay("2026-02-01T06:59:59+00:00"), "2026-01-31");
  assert.equal(instantDay("2026-02-01T07:00:00+00:00"), "2026-02-01");
  assert.equal(instantDay("2026-01-31T00:00:00+00:00"), "2026-01-30");
  assert.equal(instantDay("2028-03-01T06:00:00+00:00"), "2028-02-29");
});

test("un valor ilegible o vacio no se oculta ni se inventa", () => {
  assert.equal(formatInstant("ayer"), "ayer");
  assert.equal(formatInstant(null), "");
  assert.equal(formatInstant(undefined), "");
  assert.equal(instantDay("ayer"), null);
  assert.equal(instantDay(""), null);
  assert.equal(instantMs(null), null);
});

test("lo que se ve coincide con lo que se captura en el formulario (mismo instante, misma hora)", () => {
  for (const value of ["2026-01-31T21:30:00+00:00", "2026-01-01T03:00:00Z", "2026-07-15T12:00:05+00:00"]) {
    assert.equal(formatInstant(value).replace(" ", "T"), inputText("TIMESTAMP", value), value);
  }
});

test("displayValue: solo TIMESTAMP se convierte; DATE y DATETIME se muestran tal cual", () => {
  assert.equal(displayValue("2026-01-31T21:30:00+00:00", "TIMESTAMP"), "2026-01-31 14:30:00");
  assert.equal(displayValue("2026-01-31T21:30:00+00:00", "timestamp"), "2026-01-31 14:30:00");
  assert.equal(displayValue("2026-01-31T14:30:00", "DATETIME"), "2026-01-31T14:30:00");
  assert.equal(displayValue("2026-01-31", "DATE"), "2026-01-31");
  assert.equal(displayValue("2026-01-31T21:30:00+00:00"), "2026-01-31T21:30:00+00:00"); // sin tipo: como siempre
  assert.equal(displayValue(null, "TIMESTAMP"), "\u2014");
  assert.equal(displayValue(false, "BOOL"), "No");
});

test("fechas del sistema (auditoria, panel): hora de Hermosillo sin importar la zona del navegador", () => {
  const label = dateTimeLabel("2026-02-01T05:30:00+00:00"); // 22:30 del 31 de enero en Hermosillo (en UTC ya seria 1 de febrero)

  assert.match(label, /31/);
  assert.match(label, /10:30/);
  assert.equal(dateTimeLabel(null), "No disponible");
  assert.equal(dateTimeLabel("no es fecha"), "No disponible");
  assert.match(formatInstantLocale("2026-02-01T05:30:00+00:00", "en-CA", { dateStyle: "short", timeStyle: "short", hour12: false }), /2026-01-31/);
  assert.equal(formatInstantLocale("basura", undefined, undefined, "\u2014"), "\u2014");
});

test("las pantallas usan el modulo: la tabla, el historial, la auditoria y los dias de actualizacion", () => {
  assert.match(source("components/RecordsTable.tsx"), /field\.tipo\.toUpperCase\(\) === "TIMESTAMP" \? formatInstant\(value\)/);
  assert.match(source("components/EntityHistoryDrawer.tsx"), /displayValue\(version\.valores\[field\.nombre_campo\], field\.tipo\)/);

  const audit = source("components/AuditLog.tsx");
  assert.match(audit, /instantDay\(value\)/);
  assert.match(audit, /formatInstantLocale\(event\.fecha_evento/);
  assert.doesNotMatch(audit, /getFullYear|getMonth|getDate\(|new Date\(event\.fecha_evento\)/);

  for (const file of ["components/access/DeletionRequestsList.tsx", "app/organizations/[organizationId]/catalogs/inactive/page.tsx"]) {
    assert.match(source(file), /instantDay\(/, file);
    assert.doesNotMatch(source(file), /fecha_actualizacion\.slice\(0, 10\)|solicitado_en\)\.slice\(0, 10\)/, file);
  }

  for (const file of ["components/ExportButton.tsx", "components/QuickExportButton.tsx", "components/VendorStatusToggle.tsx"]) {
    assert.match(source(file), /todayHermosillo\(\)/, file);
    assert.doesNotMatch(source(file), /new Date\(\)\.toISOString\(\)\.slice\(0, 10\)/, file);
  }
});
