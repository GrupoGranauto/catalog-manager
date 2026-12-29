// Aprobacion del borrado definitivo: el 409 de A-28 (tabla fisica faltante) pide confirmacion y se reenvia con acknowledge_missing_table (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  MISSING_TABLE_CONFIRM_LABEL,
  MISSING_TABLE_DESCRIPTION,
  MISSING_TABLE_DETAIL_PREFIX,
  MISSING_TABLE_TITLE,
  buildApprovalBody,
  isMissingTableConflict,
  tableExistsFrom,
} from "../src/lib/deletionApproval.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));
const backendService = read(new URL("../../backend/app/services/catalog_service.py", import.meta.url));

// El mensaje real que devuelve el backend en ese 409.
function backendMissingTableMessage() {
  const block = backendService.match(/MSG_TABLE_MISSING = \(([\s\S]*?)\n\)/)[1];

  return [...block.matchAll(/"([^"]*)"/g)].map((m) => m[1]).join("");
}

test("el prefijo que detecta la interfaz es el del mensaje real del backend (si cambia, esta prueba falla)", () => {
  assert.ok(backendMissingTableMessage().startsWith(MISSING_TABLE_DETAIL_PREFIX));
});

test("reconoce SOLO el 409 de tabla faltante", () => {
  const detail = backendMissingTableMessage();

  assert.equal(isMissingTableConflict(409, { detail }), true);
  assert.equal(isMissingTableConflict(409, { detail: "El catalogo debe estar inactivo antes de eliminarlo definitivamente" }), false);
  assert.equal(isMissingTableConflict(409, { detail: "La tabla no está administrada por Catalog Manager" }), false);
  assert.equal(isMissingTableConflict(409, { detail: "El catalogo tiene una eliminacion definitiva en curso" }), false);
  assert.equal(isMissingTableConflict(409, { detail: { code: "OTRO", message: detail } }), false);
  assert.equal(isMissingTableConflict(409, null), false);
  assert.equal(isMissingTableConflict(409, {}), false);
  assert.equal(isMissingTableConflict(400, { detail }), false);                   // mismo texto con otro estado: no
  assert.equal(isMissingTableConflict(500, { detail }), false);
});

test("el cuerpo de la aprobacion solo lleva acknowledge_missing_table cuando se confirmo", () => {
  assert.deepEqual(buildApprovalBody(true), { delete_physical_table: true });
  assert.deepEqual(buildApprovalBody(false), { delete_physical_table: false });
  assert.deepEqual(buildApprovalBody(true, true), { delete_physical_table: true, acknowledge_missing_table: true });
  assert.ok(!("acknowledge_missing_table" in buildApprovalBody(true, false)));
});

test("textos del dialogo de confirmacion", () => {
  assert.equal(MISSING_TABLE_TITLE, "La tabla física no existe");
  assert.match(MISSING_TABLE_DESCRIPTION, /ya no existe o nunca fue creada/);
  assert.match(MISSING_TABLE_DESCRIPTION, /únicamente la metadata/);
  assert.match(MISSING_TABLE_DESCRIPTION, /no eliminará ninguna tabla física/);
  assert.equal(MISSING_TABLE_CONFIRM_LABEL, "Continuar y eliminar metadata");
});

test("table-status: solo un booleano valido cuenta; si no, no se sabe", () => {
  assert.equal(tableExistsFrom({ exists: false, pending: true }), false);
  assert.equal(tableExistsFrom({ exists: true }), true);
  assert.equal(tableExistsFrom({ exists: "false" }), null);
  assert.equal(tableExistsFrom({}), null);
  assert.equal(tableExistsFrom(null), null);
});

// --- el componente ----------------------------------------------------------------------------------------------------------------------

test("el 409 abre la confirmacion; confirmar reenvia con acknowledge_missing_table; cancelar no reenvia", () => {
  const code = source("components/DeletionRequestControls.tsx");

  // UI-LOADERS-1: la respuesta 409 se devuelve como resultado de la solicitud; el dialogo de aprobacion se cierra y el de confirmacion se abre DESPUES de esa respuesta (nunca antes).
  assert.match(code, /if \(!acknowledgeMissingTable && isMissingTableConflict\(response\.status, errorData\)\) \{\s*return "missingTable" as const;/);
  assert.match(code, /if \(outcome\.value === "missingTable"\) \{\s*releaseDeletion\(approvalKey\);\s*setMissingTableOpen\(true\);/);
  assert.match(code, /onConfirm=\{\(\) => void submitApproval\(true, true\)\}/);                   // reenvio con confirmacion
  assert.match(code, /onCancel=\{\(\) => setMissingTableOpen\(false\)\}/);                         // cancelar: solo cierra
  assert.equal((code.match(/approve-deletion/g) ?? []).length, 1);                                  // un unico punto que envia: cancelar no puede reenviar
  assert.match(code, /buildApprovalBody\(deletePhysicalTable, acknowledgeMissingTable\)/);
});

test("el reenvio con confirmacion no vuelve a abrir la confirmacion (sin bucle) y otros errores se muestran", () => {
  const code = source("components/DeletionRequestControls.tsx");

  assert.match(code, /!acknowledgeMissingTable && isMissingTableConflict/);
  assert.match(code, /throw new Error\(parseApiError\(response\.status, errorData, "No se pudo completar el borrado"\)\.message\)/);
});

test("la aprobacion no confirma por defecto: acknowledge solo se envia desde el dialogo de confirmacion", () => {
  const code = source("components/DeletionRequestControls.tsx");

  assert.match(code, /void submitApproval\(tableExists === false \? false : deleteFromBigQuery, false\)/);
  assert.doesNotMatch(code, /acknowledge_missing_table: true/);                                      // nunca escrito a mano: solo via buildApprovalBody
});

test("table-status previo: si la tabla no existe se avisa y no se ofrece borrarla; si no se sabe, la casilla sigue", () => {
  const code = source("components/DeletionRequestControls.tsx");

  assert.match(code, /\/catalogs\/\$\{catalogId\}\/table-status/);
  assert.match(code, /\{tableExists === false \? \(/);
  assert.match(code, /TABLE_MISSING_WARNING_TITLE/);
  assert.match(code, /TABLE_MISSING_WARNING_BODY/);
  assert.match(code, /\{tableExists === false \? \(\s*(?:\/\/[^\n]*\n\s*)?<Alert tone="warning">/);                  // la advertencia es un Alert de tono warning (su icono es el del tono, ya no uno propio)
  assert.match(code, /type="checkbox"/);                                                              // la casilla sigue existiendo cuando hay tabla o no se pudo saber
  assert.match(code, /\.catch\(\(\) => setTableExists\(null\)\)/);                                    // la comprobacion previa es solo ayuda
});