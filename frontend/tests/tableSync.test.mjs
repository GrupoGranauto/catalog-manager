// Bloqueo de salida de Campos con la tabla fisica pendiente (`npm test`): estado del backend, navegacion interna, beforeunload y desbloqueo.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  MSG_PENDING_CREATE,
  MSG_PENDING_TYPES,
  MSG_PENDING_UPDATE,
  TABLE_CHANGED_EVENT,
  ctaLabel,
  fieldsSectionPath,
  isInsideFieldsSection,
  isPending,
  isPlainNavigationClick,
  needsBeforeUnload,
  parseTableSyncStatus,
  pendingMessage,
  shouldBlockNavigation,
} from "../src/lib/tableSync.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const O = "org1";
const C = "cat1";
const ORIGIN = "https://app.example";
const FIELDS = fieldsSectionPath(O, C);

const status = (over = {}) => ({ exists: true, synchronized: true, pending: false, missing_columns: [], type_mismatches: [], physical_fields: [], ...over });
const missingTable = status({ exists: false, synchronized: false, pending: true });
const outdated = status({ synchronized: false, pending: true, missing_columns: ["EDAD"] });
const typeMismatch = status({ synchronized: false, pending: true, type_mismatches: [{ field: "EDAD", expected: "INT64", actual: "STRING" }], physical_fields: ["EDAD"] });
const synced = status();

const attempt = (target, over = {}) => ({ pending: true, organizationId: O, catalogId: C, currentPath: FIELDS, target, origin: ORIGIN, ...over });

// --- estado ---------------------------------------------------------------------------------------------------------------------------

test("tabla que no existe con campos configurados: guarda activa y se ofrece Crear tabla", () => {
  assert.equal(isPending(missingTable), true);
  assert.equal(ctaLabel(missingTable), "Crear tabla");
  assert.equal(pendingMessage(missingTable), MSG_PENDING_CREATE);
  assert.match(MSG_PENDING_CREATE, /Tabla pendiente de creación/);
});

test("estructura modificada (faltan columnas fisicas): guarda activa y se ofrece Actualizar tabla", () => {
  assert.equal(isPending(outdated), true);
  assert.equal(ctaLabel(outdated), "Actualizar tabla");
  assert.equal(pendingMessage(outdated), MSG_PENDING_UPDATE);
  assert.match(MSG_PENDING_UPDATE, /todavía no se ha aplicado a la tabla física/);
});

test("mismo nombre y tipo fisico diferente: guarda activa; Actualizar tabla no lo resuelve y se explica que hay que corregir el campo", () => {
  assert.equal(isPending(typeMismatch), true);
  assert.equal(needsBeforeUnload(typeMismatch), true);
  assert.equal(pendingMessage(typeMismatch), MSG_PENDING_TYPES);
  assert.match(MSG_PENDING_TYPES, /no puede modificarse después de crear la tabla física/);
  assert.equal(shouldBlockNavigation(attempt("/accesos", { pending: isPending(typeMismatch) })), true);
});

test("columnas faltantes y tipos desalineados a la vez: se ofrece Actualizar tabla (lo que SI se resuelve con la tabla)", () => {
  const both = status({ synchronized: false, pending: true, missing_columns: ["NUEVO"], type_mismatches: typeMismatch.type_mismatches });

  assert.equal(pendingMessage(both), MSG_PENDING_UPDATE);
});

test("tabla creada o actualizada con exito: la guarda se retira", () => {
  assert.equal(isPending(synced), false);
  assert.equal(needsBeforeUnload(synced), false);
  assert.equal(shouldBlockNavigation(attempt("/", { pending: isPending(synced) })), false);
});

test("sin lectura del backend (cargando, sin permiso, error de red) no se bloquea: no hay falso bloqueo", () => {
  for (const value of [null, undefined]) {
    assert.equal(isPending(value), false);
    assert.equal(needsBeforeUnload(value), false);
  }
});

test("el estado se lee del backend con su forma exacta; lo demas se descarta", () => {
  assert.deepEqual(parseTableSyncStatus({ exists: false, synchronized: false, pending: true, missing_columns: [] }), missingTable);
  assert.deepEqual(parseTableSyncStatus({ exists: true, synchronized: false, pending: true, missing_columns: ["EDAD", 7] }), outdated);
  assert.deepEqual(
    parseTableSyncStatus({ exists: true, synchronized: false, pending: true, missing_columns: [], type_mismatches: [{ field: "EDAD", expected: "INT64", actual: "STRING" }, { field: 1 }, null], physical_fields: ["EDAD", 9] }),
    typeMismatch,
  );
  assert.equal(parseTableSyncStatus({ exists: true }), null);
  assert.equal(parseTableSyncStatus({ exists: "si", synchronized: true, pending: false }), null);
  assert.equal(parseTableSyncStatus(null), null);
});

// --- navegacion interna ----------------------------------------------------------------------------------------------------------

test("con la tabla pendiente, el menu lateral, las migas y los enlaces internos que salen de Campos se bloquean", () => {
  for (const target of ["/", "/accesos", "/organizations/org1", `/organizations/${O}/catalogs/${C}`, `/organizations/${O}/catalogs/${C}/import`,
                        `/organizations/${O}/catalogs/otro`, "/organizations/org2", `/organizations/${O}/roles`, `${ORIGIN}/deletion-requests`]) {
    assert.equal(shouldBlockNavigation(attempt(target)), true, target);
  }
});

test("cambio de organizacion o de catalogo tambien se bloquea", () => {
  assert.equal(shouldBlockNavigation(attempt(`/organizations/otraOrg/catalogs/${C}/fields`)), true);
  assert.equal(shouldBlockNavigation(attempt(`/organizations/${O}/catalogs/otroCat/fields`)), true);
});

test("navegar dentro de Campos (lista, nuevo, editar) sigue permitido", () => {
  for (const target of [FIELDS, `${FIELDS}/`, `${FIELDS}/new`, `${FIELDS}/abc/edit`, `${FIELDS}#tabla`, `${FIELDS}?x=1`]) {
    assert.equal(shouldBlockNavigation(attempt(target)), false, target);
  }
});

test("una ruta que solo se parece a Campos no cuenta como dentro", () => {
  assert.equal(isInsideFieldsSection(`${FIELDS}x`, O, C), false);
  assert.equal(isInsideFieldsSection(`${FIELDS}-old`, O, C), false);
  assert.equal(isInsideFieldsSection(`/organizations/${O}/catalogs/${C}`, O, C), false);
  assert.equal(isInsideFieldsSection(`${FIELDS}/new`, O, C), true);
});

test("un enlace a otro sitio no es navegacion interna (lo cubre beforeunload)", () => {
  assert.equal(shouldBlockNavigation(attempt("https://otro.example/algo")), false);
  assert.equal(shouldBlockNavigation(attempt("mailto:a@b.mx")), false);
});

test("clics que no navegan esta pestana no se interceptan", () => {
  const plain = { button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false };

  assert.equal(isPlainNavigationClick(plain, { target: "", hasDownload: false }), true);
  assert.equal(isPlainNavigationClick(plain, { target: "_self", hasDownload: false }), true);
  assert.equal(isPlainNavigationClick({ ...plain, ctrlKey: true }, { target: "", hasDownload: false }), false);
  assert.equal(isPlainNavigationClick({ ...plain, metaKey: true }, { target: "", hasDownload: false }), false);
  assert.equal(isPlainNavigationClick({ ...plain, button: 1 }, { target: "", hasDownload: false }), false);
  assert.equal(isPlainNavigationClick(plain, { target: "_blank", hasDownload: false }), false);
  assert.equal(isPlainNavigationClick(plain, { target: "", hasDownload: true }), false);
});

// --- el componente ---------------------------------------------------------------------------------------------------------------

test("la guarda lee el estado del backend (no solo un useState) y lo vuelve a leer al entrar, al cambiar de ruta y cuando algo cambia", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /\/catalogs\/\$\{encodeURIComponent\(catalogId\)\}\/table-status/);
  assert.match(code, /\[catalogId, pathname, tick\]/);
  assert.match(code, /addEventListener\(TABLE_CHANGED_EVENT, refresh\)/);
  assert.doesNotMatch(code, /dirty/i);                                                              // no hay un "dirty" local que decida
  assert.match(code, /parseTableSyncStatus\(await response\.json\(\)\)/);
});

test("beforeunload se registra solo mientras haya estructura pendiente y se retira al sincronizar", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /if \(!needsBeforeUnload\(status\)\) \{\s*return;\s*\}/);
  assert.match(code, /window\.addEventListener\("beforeunload", onBeforeUnload\)/);
  assert.match(code, /return \(\) => window\.removeEventListener\("beforeunload", onBeforeUnload\)/);
  assert.match(code, /\}, \[status\]\);/);
  assert.doesNotMatch(code, /event\.returnValue = "[^"]+"/);                                          // sin texto personalizado
});

test("navegacion interna: captura el clic en el documento, lo cancela y muestra el dialogo sin 'salir de todos modos'", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /document\.addEventListener\("click", onClick, true\)/);                         // fase de captura, antes que el enrutador
  assert.match(code, /event\.preventDefault\(\);\s*event\.stopPropagation\(\);\s*setBlockedOpen\(true\)/);
  assert.match(code, /if \(!pending\) \{\s*return;\s*\}/);                                           // sin pendiente no se registra nada
  assert.match(code, /LABEL_DIALOG_BACK/);
  assert.doesNotMatch(code, /salir de todos modos|Salir de todos modos|router\.replace/i);

  // La unica navegacion programatica es la salida tras cancelar la creacion de un catalogo (ya no existe), dentro de handleCancel.
  assert.equal(code.match(/router\.push/g)?.length, 1);
  assert.ok(code.indexOf("router.push") > code.indexOf("async function handleCancel"));
});

test("el dialogo dice lo acordado y solo ofrece volver a Campos", () => {
  const lib = source("lib/tableSync.ts");

  assert.match(lib, /MSG_DIALOG_TITLE = "Cambios pendientes"/);
  assert.match(lib, /Debes crear o actualizar la tabla física antes de salir de Campos\./);
  assert.match(lib, /LABEL_DIALOG_BACK = "Volver a Campos"/);
});

test("la alerta es ambar suave con AlertTriangle y SIN boton de crear/actualizar tabla (eso vive solo en el boton principal); al sincronizar muestra 'Tabla actualizada'", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /<Alert[\s\S]*?tone="warning"/);                                   // aviso ambar del sistema (Alert): fondo warning-soft e icono TriangleAlert
  assert.match(source("components/ui/Alert.tsx"), /border-warning-border bg-warning-soft text-warning/);
  assert.match(source("components/ui/Alert.tsx"), /TriangleAlert/);
  assert.doesNotMatch(code, /ctaLabel|create-table|Crear tabla|Actualizar tabla/);
  assert.match(code, /MSG_SYNCED/);
  assert.match(code, /MSG_PENDING_TITLE/);
});

test("el boton principal Crear tabla fisica / Actualizar tabla se conserva", () => {
  const button = source("components/CreateTableButton.tsx");

  assert.match(button, /"Actualizar tabla"/);
  assert.match(button, /"Crear tabla física"/);
  assert.match(button, /\/create-table`/);
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx"), /<CreateTableButton/);
});

test("crear/actualizar la tabla y borrar un campo avisan a la guarda para releer el estado", () => {
  assert.match(source("components/CreateTableButton.tsx"), /window\.dispatchEvent\(new Event\(TABLE_CHANGED_EVENT\)\)/);
  assert.match(source("components/DeleteCatalogFieldButton.tsx"), /window\.dispatchEvent\(new Event\(TABLE_CHANGED_EVENT\)\)/);
  assert.equal(TABLE_CHANGED_EVENT, "catalog-table-changed");
});

test("la guarda envuelve toda la seccion Campos (lista, nuevo y editar) con un layout", () => {
  const layout = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/layout.tsx");

  assert.match(layout, /<TableSyncGuard organizationId=\{organizationId\} catalogId=\{catalogId\}>\s*\{children\}/);
});

test("la guarda no afecta a registros, importacion ni exportacion: solo vive bajo /fields", () => {
  for (const path of ["components/RecordsTable.tsx", "app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx",
                      "app/organizations/[organizationId]/catalogs/[catalogId]/import/page.tsx", "components/ImportRecordsForm.tsx", "components/ExportButton.tsx"]) {
    assert.doesNotMatch(source(path), /TableSyncGuard|tableSync/, path);
  }
});