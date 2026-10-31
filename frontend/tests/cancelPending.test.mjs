// Cancelar cambios pendientes de la tabla fisica y campos de imagen protegidos (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { deleteProtection, isDeleteProtected } from "../src/lib/imageProtection.ts";
import {
  MSG_CANCEL_NEW_BODY,
  MSG_CANCEL_NEW_TITLE,
  canCancelPending,
  cancelFieldsBody,
  cancelsNewCatalog,
  parseCancelResult,
  pendingFieldNames,
} from "../src/lib/tableSync.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

const status = (over = {}) => ({ exists: true, synchronized: true, pending: false, missing_columns: [], type_mismatches: [], physical_fields: [], ...over });
const draft = status({ exists: false, synchronized: false, pending: true });
const withNewFields = status({ synchronized: false, pending: true, missing_columns: ["D", "E", "fecha_creacion"] });
const typesOnly = status({ synchronized: false, pending: true, type_mismatches: [{ field: "A", expected: "INT64", actual: "STRING" }] });
const viewOnly = status({ synchronized: false, pending: true, view_pending: true });

// --- cuando se ofrece Cancelar --------------------------------------------------------------------------------------------------------

test("catalogo nuevo sin tabla: Cancelar se ofrece y cancela la creacion", () => {
  assert.equal(canCancelPending(draft), true);
  assert.equal(cancelsNewCatalog(draft), true);
});

test("tabla existente con campos agregados: Cancelar se ofrece y solo lista campos reales (no columnas del sistema)", () => {
  assert.equal(canCancelPending(withNewFields), true);
  assert.equal(cancelsNewCatalog(withNewFields), false);
  assert.deepEqual(pendingFieldNames(withNewFields), ["D", "E"]);
});

test("tipos desalineados o solo la vista pendiente no se pueden cancelar automaticamente: no se ofrece", () => {
  assert.equal(canCancelPending(typesOnly), false);
  assert.equal(canCancelPending(viewOnly), false);
});

test("sin pendientes, o sin lectura del backend, no hay Cancelar", () => {
  for (const value of [status(), null, undefined]) {
    assert.equal(canCancelPending(value), false);
  }
});

// --- textos de la confirmacion --------------------------------------------------------------------------------------------------------

test("catalogo nuevo: el modal dice lo acordado", () => {
  assert.equal(MSG_CANCEL_NEW_TITLE, "¿Cancelar la creación del catálogo?");
  assert.match(MSG_CANCEL_NEW_BODY, /El catálogo y los campos configurados serán eliminados porque la tabla física todavía no ha sido creada\./);
  assert.match(MSG_CANCEL_NEW_BODY, /Esta acción no creará ni modificará ninguna tabla en BigQuery\./);
});

test("tabla existente: el modal nombra los campos que se descartan y aclara que lo demas no cambia", () => {
  const body = cancelFieldsBody(withNewFields);

  assert.match(body, /D, E/);
  assert.doesNotMatch(body, /fecha_creacion/);
  assert.match(body, /El catálogo, la tabla física, los demás campos y los registros no se modifican/);
});

// --- resultado del backend ------------------------------------------------------------------------------------------------------------

test("parseCancelResult acepta solo los modos del backend", () => {
  assert.deepEqual(parseCancelResult({ mode: "pending_fields_discarded", removed_fields: ["D", 3, "E"] }), { mode: "pending_fields_discarded", removedFields: ["D", "E"] });
  assert.equal(parseCancelResult({ mode: "catalog_creation_cancelled", removed_fields: [] })?.mode, "catalog_creation_cancelled");
  assert.equal(parseCancelResult({ mode: "nothing_to_cancel" })?.mode, "nothing_to_cancel");

  for (const bad of [null, "x", {}, { mode: "otro" }]) {
    assert.equal(parseCancelResult(bad), null);
  }
});

// --- el componente: una sola operacion del backend, sin borrados sueltos --------------------------------------------------------------

test("la guarda llama a UNA operacion del backend y no borra campos ni catalogo por su cuenta", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /\/cancel-pending`, \{ method: "POST" \}/);
  assert.doesNotMatch(code, /method: "DELETE"/);
  assert.doesNotMatch(code, /\/fields\/|\/catalogs\/\$\{[^}]+\}`/);
});

test("Cancelar con confirmacion: cerrar el modal (Volver / Escape) no muta nada", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /<ConfirmDialog\s+open=\{cancelOpen\}/);
  assert.match(code, /onCancel=\{\(\) => setCancelOpen\(false\)\}/);
  assert.match(code, /onClick=\{\(\) => setCancelOpen\(true\)\}/);                 // el boton solo abre el modal
  assert.equal(code.match(/\/cancel-pending/g)?.length, 1);                         // la unica llamada esta en handleCancel, tras confirmar
  assert.match(code, /onConfirm=\{\(\) => void handleCancel\(\)\}/);
  assert.match(code, /cancelLabel=\{LABEL_CANCEL_BACK\}/);
});

test("tras cancelar: borrador a la lista de catalogos de la organizacion; campos descartados releen estado y campos", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /catalog_creation_cancelled/);
  assert.match(code, /router\.push\(`\/organizations\/\$\{organizationId\}`\)/);
  assert.match(code, /router\.refresh\(\);\s*\/\/ campos, estado de la tabla y alerta se vuelven a leer\s*refresh\(\);/);

  // Regresion (QA en produccion): tras cancelar un borrador NO se refresca la ruta actual: re-renderizaria /fields de un catalogo ya eliminado y mostraria un error.
  const branch = code.slice(code.indexOf('parseCancelResult(data)?.mode === "catalog_creation_cancelled"'), code.indexOf("return;", code.indexOf("router.push")));

  assert.ok(branch.includes("router.push"));
  assert.doesNotMatch(branch, /router\.refresh\(\)\s*;/);

  // Regresion (QA en produccion): la guarda de historial hace history.back() al retirarse y deshacia un router.push de la misma pasada: se navega DESPUES.
  assert.match(branch, /setStatus\(null\);/);
  assert.match(branch, /window\.setTimeout\(\(\) => router\.push\(`\/organizations\/\$\{organizationId\}`\), GUARD_RELEASE_MS\)/);
  assert.match(code, /const GUARD_RELEASE_MS = \d+;/);
  assert.match(source("lib/backGuard.ts"), /history\.back\(\)/);                    // el motivo del margen sigue siendo cierto
});

test("Cancelar solo se dibuja cuando hay algo que cancelar", () => {
  assert.match(source("components/TableSyncGuard.tsx"), /\{canCancelPending\(status\) && \(/);
});

test("las acciones de auditoria nuevas tienen etiqueta", () => {
  const log = source("components/AuditLog.tsx");

  assert.match(log, /CANCEL_CATALOG_CREATION: "Cancelar creación de catálogo"/);
  assert.match(log, /CANCEL_PENDING_FIELDS: "Descartar campos pendientes"/);
});

// --- campos de imagen protegidos ------------------------------------------------------------------------------------------------------

const IMG = { permite_imagenes: true, campo_nombre_imagen: "FANDI_IMG" };
const field = (nombre, tipo = "STRING", extra = {}) => ({ campo_id: `id-${nombre}`, nombre_campo: nombre, tipo, activo: true, ...extra });
const FANDI = field("FANDI_IMG");
const FOTO = field("FOTO", "IMAGEN");
const NOMBRE = field("NOMBRE");

test("campo de nombre de imagen: Eliminar oculto", () => {
  assert.equal(deleteProtection(IMG, [FANDI, FOTO, NOMBRE], FANDI), "image_name_field_required");
  assert.equal(isDeleteProtected({ ...IMG, campo_nombre_imagen: "fandi_img" }, [FANDI, FOTO, NOMBRE], FANDI), true);       // sin distinguir mayusculas
});

test("unico campo IMAGEN activo: Eliminar oculto", () => {
  assert.equal(deleteProtection(IMG, [FANDI, FOTO, NOMBRE], FOTO), "image_field_required");
});

test("campo normal: Eliminar visible", () => {
  assert.equal(deleteProtection(IMG, [FANDI, FOTO, NOMBRE], NOMBRE), null);
  assert.equal(isDeleteProtected(IMG, [FANDI, FOTO, NOMBRE], NOMBRE), false);
});

test("con dos campos IMAGEN se puede eliminar uno (regla del backend), pero no el de nombre de imagen", () => {
  const foto2 = field("FOTO_2", "IMAGEN");

  assert.equal(deleteProtection(IMG, [FANDI, FOTO, foto2], FOTO), null);
  assert.equal(deleteProtection(IMG, [FANDI, FOTO, foto2], foto2), null);
  assert.equal(deleteProtection(IMG, [FANDI, FOTO, foto2], FANDI), "image_name_field_required");
});

test("un IMAGEN inactivo no cuenta como segundo IMAGEN", () => {
  const inactive = field("VIEJA", "IMAGEN", { activo: false });

  assert.equal(deleteProtection(IMG, [FANDI, FOTO, inactive], FOTO), "image_field_required");
});

test("sin imagenes en el catalogo, o sin datos de configuracion, no se oculta nada (el backend sigue siendo la autoridad)", () => {
  assert.equal(deleteProtection({ permite_imagenes: false, campo_nombre_imagen: "FANDI_IMG" }, [FANDI, FOTO], FANDI), null);

  for (const catalog of [null, undefined, {}]) {
    assert.equal(deleteProtection(catalog, [FANDI, FOTO], FOTO), null);
  }
});

test("la lista de campos oculta SOLO la accion eliminar: la fila y Editar siguen", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.match(page, /\{!isDeleteProtected\(schema\.catalog, fields, field\) && \(\s*<DeleteCatalogFieldButton/);
  assert.match(page, /title="Editar campo"/);
  assert.match(page, /\{fields\.map\(\(field\) => \(\s*<tr key=\{field\.campo_id\}/);                                    // todas las filas se dibujan
});
