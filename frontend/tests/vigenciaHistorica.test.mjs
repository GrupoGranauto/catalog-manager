// Historial por vigencia, bloque H-D (frontend): modo, creacion, configuracion, lista actual, historial, nueva vigencia, futura, baja, reingreso, correccion, version obsoleta, conflicto de
// serializacion, importacion, exportacion y permisos (`npm test`). La regla vive en el backend (catalog_vigencia.py / temporal_*.py); aqui se prueba lo que la interfaz decide y envia.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { buildCreateCatalogPayload } from "../src/lib/catalogType.ts";
import * as V from "../src/lib/catalogVigencia.ts";
import { TEMPORAL_CODES, TEMPORAL_MESSAGES, needsReload, parseTemporalFailure, rowsText } from "../src/lib/temporalErrors.ts";
import { canEditRecords, canManageCatalog, canManageFields } from "../src/lib/uiPermissions.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const { default: VigenciaBadge } = await loadTsx("@/components/ui/VigenciaBadge");
const { displayValue, parseAll, parseFieldText, textOf } = await loadTsx("@/lib/temporalValues");

const FIELDS = [
  { nombre_campo: "ID", etiqueta: "Id", tipo: "STRING", clave_negocio: true, versionado: false },
  { nombre_campo: "NOMBRE", etiqueta: "Nombre", tipo: "STRING" },
  { nombre_campo: "AGENCIA", etiqueta: "Agencia", tipo: "STRING", versionado: true },
  { nombre_campo: "TOTAL", etiqueta: "Total", tipo: "NUMERIC", calculado: true },
  { nombre_campo: "FOTO", etiqueta: "Foto", tipo: "IMAGEN" },
];

// ------------------------------------------------------------------ 1) modo de vigencia: solo de la metadata
test("el modo sale SIEMPRE de modo_vigencia (nunca del nombre, las columnas o _vigencia_*)", () => {
  assert.equal(V.vigenciaModeOf({ modo_vigencia: "historico" }), "historico");
  assert.equal(V.vigenciaModeOf({ modo_vigencia: " HISTORICO " }), "historico");

  for (const catalog of [null, undefined, {}, { modo_vigencia: null }, { modo_vigencia: "raro" }, { modo_vigencia: 3 }, { nombre: "Historico", _vigencia_desde: "2026-01-01" }]) {
    assert.equal(V.vigenciaModeOf(catalog), "actual");
    assert.equal(V.isHistoricCatalog(catalog), false);
  }

  assert.equal(V.isHistoricCatalog({ modo_vigencia: "historico" }), true);
});

test("la pantalla del catalogo decide por modo_vigencia y no por columnas", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(page, /isHistoricCatalog\(schemaResponse\.catalog\)/);
  assert.doesNotMatch(page, /_vigencia_/);
});

test("el badge de vigencia solo aparece en un historico y comunica el modo con texto", () => {
  assert.equal(renderToStaticMarkup(createElement(VigenciaBadge, { catalog: { modo_vigencia: "actual" } })), "");
  assert.equal(renderToStaticMarkup(createElement(VigenciaBadge, { catalog: {} })), "");

  const html = renderToStaticMarkup(createElement(VigenciaBadge, { catalog: { modo_vigencia: "historico" } }));

  assert.match(html, /Histórico/);
  assert.match(html, /Vigencia del catálogo/);
});

// ------------------------------------------------------------------ 2) creacion: Actual | Historico, independiente del tipo
test("el payload de creacion envia modo_vigencia solo cuando es historico", () => {
  const base = { organizationId: "o", nombre: "n", descripcion: "", tablaBigquery: "t", type: "normal", permiteImagenes: false, campoNombreImagen: null, carpetaImagenes: "" };

  assert.equal("modo_vigencia" in buildCreateCatalogPayload({ ...base }), false);
  assert.equal("modo_vigencia" in buildCreateCatalogPayload({ ...base, modoVigencia: "actual" }), false);
  assert.equal(buildCreateCatalogPayload({ ...base, modoVigencia: "historico" }).modo_vigencia, "historico");
  assert.equal(buildCreateCatalogPayload({ ...base, modoVigencia: "historico" }).tipo_catalogo, "normal");        // dimensiones separadas
  assert.deepEqual(V.vigenciaPayload("actual"), {});
  assert.deepEqual(V.vigenciaPayload("historico"), { modo_vigencia: "historico" });
});

test("Objetivos + Historico y Historico + archivo se impiden antes del envio", () => {
  assert.equal(V.historicUnavailableReason({ type: "objetivos", hasFile: false }), V.MSG_HISTORIC_NO_OBJECTIVES);
  assert.equal(V.historicUnavailableReason({ type: "normal", hasFile: true }), V.MSG_HISTORIC_NO_FILE);
  assert.equal(V.historicUnavailableReason({ type: "normal", hasFile: false }), null);
  assert.equal(V.effectiveVigenciaMode("historico", { type: "objetivos", hasFile: false }), "actual");
  assert.equal(V.effectiveVigenciaMode("historico", { type: "normal", hasFile: true }), "actual");
  assert.equal(V.effectiveVigenciaMode("historico", { type: "normal", hasFile: false }), "historico");
  assert.equal(V.effectiveVigenciaMode("actual", { type: "objetivos", hasFile: false }), "actual");
  assert.equal(V.objectivesUnavailableReason("historico"), V.MSG_HISTORIC_NO_OBJECTIVES);
  assert.equal(V.objectivesUnavailableReason("actual"), null);
});

test("imagenes: un historico las admite por nombre de archivo, con su explicacion y el campo que las nombra obligatorio", () => {
  const form = source("components/NewCatalogForm.tsx");

  assert.match(V.MSG_HISTORIC_IMAGES_BY_NAME, /no se suben desde la app/);
  assert.match(form, /const allowImages = imagesAllowed\(effectiveType\);/);
  assert.match(form, /data-historic-images/);
  assert.match(form, /required=\{historic\}/);
});

test("el formulario de creacion usa un control separado del tipo y lo bloquea con motivo visible", () => {
  const form = source("components/NewCatalogForm.tsx");

  assert.match(form, /ariaLabel="Vigencia del catálogo"/);
  assert.match(form, /ariaLabel="Tipo de catálogo"/);
  assert.match(form, /disabled: mode === "historico" && historicBlockedReason !== null/);
  assert.match(form, /disabled: type === "objetivos" && objectivesBlockedReason !== null/);
  assert.match(form, /modoVigencia: effectiveMode/);
  assert.match(form, /data-historic-blocked/);
  assert.match(form, /setVigenciaMode\("actual"\)/);                                    // elegir un archivo vuelve a Actual
  assert.match(form, /\{MSG_OBJECTIVES_NO_IMAGES\}/);
  assert.match(form, /disabled=\{!allowImages\}/);
});

test("en el historico automatico se pueden marcar varios campos que generan vigencia", () => {
  const panel = source("components/VigenciaConfigPanel.tsx");

  assert.match(panel, /setList\(\[\.\.\.list, name\]\);/);
  assert.doesNotMatch(panel, /autoStartField && list === versioned/);
});

// ------------------------------------------------------------------ 3) configuracion de clave y versionados
test("campos configurables: sin calculados, imagenes ni columnas tecnicas", () => {
  assert.deepEqual(V.configurableFields([...FIELDS, { nombre_campo: "_version", tipo: "INT64" }, { nombre_campo: "_entidad_id", tipo: "STRING" }]).map((f) => f.nombre_campo), ["ID", "NOMBRE", "AGENCIA"]);

  for (const name of V.TECHNICAL_COLUMNS) {
    assert.equal(V.isTechnicalColumn(name), true);
  }

  assert.equal(V.isTechnicalColumn("NOMBRE"), false);
});

test("validacion de la configuracion: clave obligatoria (simple o compuesta), versionados opcionales, sin solapes", () => {
  assert.equal(V.validateConfig({ clave_negocio: [], versionado: [] }, FIELDS), V.MSG_CONFIG_NEEDS_KEY);                   // sin ninguna clave: no se puede continuar
  assert.equal(V.validateConfig({ clave_negocio: ["ID"], versionado: [] }, FIELDS), null);                                    // cero versionados es valido
  assert.equal(V.validateConfig({ clave_negocio: ["ID", "NOMBRE"], versionado: ["AGENCIA"] }, FIELDS), null);                // clave compuesta
  assert.equal(V.validateConfig({ clave_negocio: ["ID"], versionado: ["ID"] }, FIELDS), V.MSG_CONFIG_OVERLAP);
  assert.equal(V.validateConfig({ clave_negocio: ["TOTAL"], versionado: [] }, FIELDS), V.MSG_CONFIG_UNKNOWN);                 // calculado
  assert.equal(V.validateConfig({ clave_negocio: ["_version"], versionado: [] }, FIELDS), V.MSG_CONFIG_UNKNOWN);              // tecnica
  assert.equal(V.validateConfig({ clave_negocio: ["ID"], versionado: ["FOTO"] }, FIELDS), V.MSG_CONFIG_UNKNOWN);              // imagen
});

test("configuracion guardada y comparacion", () => {
  const saved = V.savedConfig(FIELDS);

  assert.deepEqual(saved, { clave_negocio: ["ID"], versionado: ["AGENCIA"] });
  assert.equal(V.hasSavedKey(FIELDS), true);
  assert.equal(V.hasSavedKey([{ nombre_campo: "A", tipo: "STRING" }]), false);
  assert.equal(V.sameConfig(saved, { clave_negocio: ["ID"], versionado: ["AGENCIA"] }), true);
  assert.equal(V.sameConfig(saved, { clave_negocio: ["ID", "NOMBRE"], versionado: ["AGENCIA"] }), false);
  assert.deepEqual(V.inFieldOrder(["AGENCIA", "ID"], FIELDS), ["ID", "AGENCIA"]);
});

test("crear la tabla historica exige la clave guardada; despues de crearla no se bloquea", () => {
  assert.equal(V.createTableBlockedReason(false, false, []), null);                                   // actual: nunca
  assert.equal(V.createTableBlockedReason(true, true, []), null);                                     // tabla ya creada
  assert.match(V.createTableBlockedReason(true, false, [{ nombre_campo: "A", tipo: "STRING" }]), /clave de negocio/);
  assert.equal(V.createTableBlockedReason(true, false, FIELDS), null);
});

test("la configuracion es de solo lectura e inmutable despues de crear la tabla, sin controles falsos", () => {
  const panel = source("components/VigenciaConfigPanel.tsx");

  assert.match(panel, /const editable = canEdit && !tableExists/);
  assert.match(panel, /MSG_CONFIG_IMMUTABLE/);
  assert.match(panel, /data-config-locked/);
  assert.match(panel, /\/vigencia-config/);
  assert.match(panel, /method: "PUT"/);
  assert.match(panel, /editable \? \(\s*<input/);                                                       // checkbox solo si es editable
  assert.match(panel, /disabled=\{problem !== null \|\| unchanged\}/);
  assert.match(panel, /\{editable && options\.length > 0 && \(/);                                       // guardar solo si es editable

  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.match(page, /tableExists=\{tableStatus\.exists\}/);
  assert.match(page, /createTableBlockedReason\(historic, tableStatus\.exists, fields\)/);

  const button = source("components/CreateTableButton.tsx");

  // UI-LOADERS-1: LoadingButton; `loading` (solicitud o recarga en curso) lo deshabilita y `disabled` conserva el bloqueo por configuracion.
  assert.match(button, /loading=\{creating \|\| refreshing\}/);
  assert.match(button, /disabled=\{blockedReason !== null\}/);
});

test("la configuracion no ofrece columnas tecnicas", () => {
  const options = V.configurableFields([...FIELDS, { nombre_campo: "_vigencia_desde", tipo: "DATE" }, { nombre_campo: "_vigencia_hasta", tipo: "DATE" }]);

  assert.equal(options.some((f) => f.nombre_campo.startsWith("_")), false);
});

// ------------------------------------------------------------------ 4) fechas: DATE de negocio, `hasta` exclusiva
test("fechas: validacion, aritmetica y formato sin zona horaria", () => {
  assert.equal(V.isIsoDate("2026-03-15"), true);

  for (const bad of ["", "2026-3-15", "15/03/2026", "2026-02-30", "2026-13-01", "2026-03-15T00:00:00", null, undefined, 20260315]) {
    assert.equal(V.isIsoDate(bad), false, String(bad));
  }

  assert.equal(V.addDays("2026-03-01", -1), "2026-02-28");
  assert.equal(V.addDays("2024-03-01", -1), "2024-02-29");
  assert.equal(V.addDays("2026-12-31", 1), "2027-01-01");
  assert.equal(V.formatBusinessDate("2026-03-14"), "14 mar 2026");
  assert.equal(V.formatBusinessDate("2026-01-05"), "5 ene 2026");
  assert.equal(V.formatBusinessDate(null), "—");
  assert.equal(V.formatBusinessDate("basura"), "—");
});

test("hoy se calcula en Hermosillo (UTC-7), igual que el backend", () => {
  assert.equal(V.todayHermosillo(new Date("2026-11-12T05:00:00Z")), "2026-11-11");
  assert.equal(V.todayHermosillo(new Date("2026-11-12T07:00:00Z")), "2026-11-12");
  assert.equal(V.todayHermosillo(new Date("2026-11-12T06:59:00Z")), "2026-11-11");
});

test("_vigencia_hasta exclusiva se muestra como fecha de baja (hasta - 1 dia)", () => {
  assert.equal(V.bajaFromHasta("2026-03-15"), "2026-03-14");
  assert.equal(V.bajaFromHasta("2026-03-01"), "2026-02-28");
  assert.equal(V.bajaFromHasta(null), null);

  const closed = V.vigenciaText({ vigencia_desde: "2026-01-01", vigencia_hasta: "2026-03-15", fecha_baja: "2026-03-14" });

  assert.deepEqual(closed, { desde: "1 ene 2026", baja: "14 mar 2026" });
  assert.deepEqual(V.vigenciaText({ vigencia_desde: "2026-01-01", vigencia_hasta: null }), { desde: "1 ene 2026", baja: null });
  assert.deepEqual(V.vigenciaText({ vigencia_desde: "2026-01-01", vigencia_hasta: "2026-03-15" }), { desde: "1 ene 2026", baja: "14 mar 2026" });         // sin fecha_baja del backend: se deriva
});

test("la fecha de la fila de la lista tambien se traduce a lenguaje de negocio", () => {
  assert.deepEqual(V.rowVigenciaText({ _vigencia_desde: "2026-01-01", _vigencia_hasta: "2026-03-15" }), { desde: "1 ene 2026", baja: "14 mar 2026" });
  assert.deepEqual(V.rowVigenciaText({ _vigencia_desde: "2026-01-01", _vigencia_hasta: null }), { desde: "1 ene 2026", baja: null });
});

// ------------------------------------------------------------------ 5) lista actual / estado
test("la lista de un historico pide el estado actual por omision y todas las versiones solo si se elige", () => {
  assert.equal(V.listVigenciaParam(true, "actual"), null);          // el backend ya devuelve __actual por omision
  assert.equal(V.listVigenciaParam(true, "todos"), "todos");
  assert.equal(V.listVigenciaParam(false, "todos"), null);          // un catalogo actual no manda el parametro

  const table = source("components/RecordsTable.tsx");

  assert.match(source("components/RecordsViewProvider.tsx"), /useState<ListScope>\("actual"\)/);
  assert.match(table, /listScopeOptions\(seesHistory\)/);
  // Sin permiso de historial se ofrecen las bajas vigentes en lugar de todas las versiones.
  assert.deepEqual(V.listScopeOptions(true), ["actual", "todos"]);
  assert.deepEqual(V.listScopeOptions(false), ["actual", "bajas"]);
  assert.equal(V.listVigenciaParam(true, "bajas"), "bajas");
  assert.match(table, /listVigenciaParam\(historic, listScope\)/);
  assert.doesNotMatch(table.match(/function HistoricRowActions[\s\S]*$/)[0], /DeleteRecordButton/);                  // sin eliminar en historico
  assert.match(table, /\{historic \? \(\s*<HistoricRowActions/);                                                        // el flujo normal conserva eliminar/estatus en la rama else
  assert.match(table, /\{showDelete && !retains && \(\s*<DeleteRecordButton/);
});

test("estado de una fila frente a hoy: vigente / programada / cerrada (hasta exclusiva)", () => {
  const today = "2026-06-01";

  assert.equal(V.rowStatus({ _vigencia_desde: "2026-01-01", _vigencia_hasta: null }, today), "vigente");
  assert.equal(V.rowStatus({ _vigencia_desde: "2026-01-01", _vigencia_hasta: "2026-06-02" }, today), "vigente");       // hoy < hasta
  assert.equal(V.rowStatus({ _vigencia_desde: "2026-01-01", _vigencia_hasta: "2026-06-01" }, today), "cerrada");       // hasta == hoy: ya no esta en vigor
  assert.equal(V.rowStatus({ _vigencia_desde: "2026-06-02", _vigencia_hasta: null }, today), "programada");
  assert.equal(V.rowStatus({ _vigencia_desde: "2026-06-01", _vigencia_hasta: null }, today), "vigente");
  assert.equal(V.rowStatus({}, today), null);
  assert.equal(V.rowStatus({ _vigencia_desde: "2026-01-01T00:00:00", _vigencia_hasta: null }, today), "vigente");
});

test("identidad de una fila y etiqueta de entidad", () => {
  assert.deepEqual(V.entityRowOf({ _entidad_id: "e1", _version: 3, registro_id: "r9" }), { entidadId: "e1", version: 3, registroId: "r9" });
  assert.deepEqual(V.entityRowOf({ _entidad_id: "e1", _version: "4", registro_id: "r9" }), { entidadId: "e1", version: 4, registroId: "r9" });
  assert.deepEqual(V.entityRowOf({}), { entidadId: null, version: null, registroId: "" });
  assert.equal(V.entityLabel({ ID: "A1", EMPRESA: "E1", SUC: "S2" }, ["ID"]), "A1");
  assert.equal(V.entityLabel({ EMPRESA: "E1", SUC: "S2" }, ["EMPRESA", "SUC"]), "E1 / S2");
  assert.equal(V.entityLabel({}, ["ID"]), "registro");
});

// ------------------------------------------------------------------ 6) historial
const HISTORY = [
  { registro_id: "r1", version: 1, vigencia_desde: "2026-01-01", vigencia_hasta: "2026-03-15", fecha_baja: "2026-03-14", vigente: false, futura: false, valores: { ID: "A1", AGENCIA: "Hermosillo" } },
  { registro_id: "r2", version: 2, vigencia_desde: "2026-03-15", vigencia_hasta: "2027-01-01", fecha_baja: "2026-12-31", vigente: true, futura: false, valores: { ID: "A1", AGENCIA: "Nogales" } },
  { registro_id: "r3", version: 3, vigencia_desde: "2027-01-01", vigencia_hasta: null, fecha_baja: null, vigente: false, futura: true, valores: { ID: "A1", AGENCIA: "Cancún" } },
];

test("historial: mas reciente primero, estados en TEXTO y fechas de negocio", () => {
  assert.deepEqual(V.sortedVersions(HISTORY).map((v) => v.version), [3, 2, 1]);
  assert.deepEqual(HISTORY.map(V.versionStatus), ["cerrada", "vigente", "programada"]);
  assert.deepEqual(HISTORY.map((v) => V.VERSION_STATUS_LABELS[V.versionStatus(v)]), ["Cerrada", "Vigente", "Programada"]);
  assert.equal(V.versionStatus({ vigente: true, futura: true }), "programada");

  // El orden no depende de la posicion recibida.
  assert.deepEqual(V.sortedVersions([HISTORY[1], HISTORY[2], HISTORY[0]]).map((v) => v.version), [3, 2, 1]);

  const drawer = source("components/EntityHistoryDrawer.tsx");

  assert.match(drawer, /<Badge tone=\{VERSION_STATUS_TONES\[status\]\}>\{VERSION_STATUS_LABELS\[status\]\}<\/Badge>/);     // texto, no solo color
  assert.match(drawer, /Fecha de baja: \$\{dates\.baja\}/);
  assert.match(drawer, /Sin fecha de baja/);
  assert.match(drawer, /aria-label="Versiones del registro"/);
});

test("estado de la entidad: la version esperada es la REAL recibida, nunca un conteo", () => {
  const state = V.entityState(HISTORY);

  assert.equal(state.expectedVersion, 3);
  assert.equal(state.open, true);
  assert.equal(V.canChangeEntity(state), true);
  assert.equal(V.canCloseEntity(state), true);
  assert.equal(V.canReactivateEntity(state), false);

  // Versiones con huecos de numeracion: sigue siendo el numero real, no la cantidad.
  const gapped = V.entityState([{ ...HISTORY[0], version: 4 }, { ...HISTORY[1], version: 9, vigencia_hasta: "2027-02-01" }]);

  assert.equal(gapped.expectedVersion, 9);
  assert.notEqual(gapped.expectedVersion, 2);

  const closed = V.entityState([HISTORY[0]]);

  assert.equal(closed.open, false);
  assert.equal(V.canReactivateEntity(closed), true);
  assert.equal(V.canChangeEntity(closed), false);
  assert.equal(V.canCloseEntity(closed), false);

  const none = V.entityState([]);

  assert.equal(none.expectedVersion, null);
  assert.equal(V.canReactivateEntity(none), false);
});

// ------------------------------------------------------------------ 7) crear entidad / nueva vigencia / futura / retroactiva
test("alta: la fecha efectiva es explicita y viaja en el cuerpo", () => {
  assert.deepEqual(V.buildCreateEntityPayload({ ID: "A1", NOMBRE: "Ana" }, "2026-01-01"), { ID: "A1", NOMBRE: "Ana", fecha_efectiva: "2026-01-01" });
  assert.equal(V.effectiveDateError(""), V.MSG_EFFECTIVE_REQUIRED);
  assert.equal(V.effectiveDateError("2026-02-30"), V.MSG_EFFECTIVE_REQUIRED);
  assert.equal(V.effectiveDateError("2026-01-01"), null);

  const form = source("components/DynamicRecordForm.tsx");

  assert.match(form, /const \[effectiveDate, setEffectiveDate\] = useState\(""\)/);                                  // sin «hoy» silencioso
  assert.match(form, /buildCreateEntityPayload\(payload, effectiveDate\)/);
  assert.match(form, /const problem = effectiveDateError\(effectiveDate\);/);
});

test("cuerpos de peticion: expected_version real y campos que cambian", () => {
  assert.deepEqual(V.buildChangePayload({ values: { AGENCIA: "N" }, effectiveDate: "2026-06-01", expectedVersion: 7 }), { fecha_efectiva: "2026-06-01", expected_version: 7, values: { AGENCIA: "N" } });
  assert.deepEqual(V.buildClosePayload({ closeDate: "2026-06-30", expectedVersion: 7 }), { fecha_baja: "2026-06-30", expected_version: 7 });
  assert.deepEqual(V.buildReactivatePayload({ startDate: "2026-09-01", expectedVersion: 7 }), { fecha_inicio: "2026-09-01", expected_version: 7 });
  assert.deepEqual(V.buildReactivatePayload({ startDate: "2026-09-01", expectedVersion: 7, values: { AGENCIA: "N" } }), { fecha_inicio: "2026-09-01", expected_version: 7, values: { AGENCIA: "N" } });
  assert.deepEqual(V.buildReactivatePayload({ startDate: "2026-09-01", expectedVersion: 7, values: {} }), { fecha_inicio: "2026-09-01", expected_version: 7 });

  assert.deepEqual(V.changedValues({ A: "x", B: 1, C: null }, { A: "x", B: 2, C: "" }), { B: 2 });                    // null y vacio son lo mismo; solo lo que cambia
});

test("fecha pasada: advertencia; futura: se programa; hoy: normal", () => {
  const today = "2026-06-01";

  assert.equal(V.effectiveKind("2026-05-01", today), "pasada");
  assert.equal(V.effectiveKind("2026-06-01", today), "hoy");
  assert.equal(V.effectiveKind("2026-07-01", today), "futura");
  assert.equal(V.effectiveKind("", today), "invalida");
  assert.equal(V.MSG_RETROACTIVE_WARNING, "Este cambio modificará la vigencia histórica desde la fecha indicada.");

  const dialog = source("components/EntityActionDialog.tsx");

  assert.match(dialog, /kindOfDate === "pasada" && kind !== "close"/);
  assert.match(dialog, /MSG_RETROACTIVE_WARNING/);
  assert.match(dialog, /kindOfDate === "futura" && kind !== "close"/);
  assert.match(dialog, /MSG_FUTURE_NOTE/);
});

test("la nueva vigencia usa su propia accion (no la edicion normal) y solo edita campos versionados", () => {
  const drawer = source("components/EntityHistoryDrawer.tsx");

  assert.match(drawer, /Nueva vigencia/);
  assert.match(drawer, /versionedFields = fields\.filter\(\(field\) => field\.versionado === true\)/);

  const dialog = source("components/EntityActionDialog.tsx");

  assert.match(dialog, /Modifica al menos un campo para crear una nueva vigencia/);
  assert.match(dialog, /data-effect-summary/);
  assert.match(dialog, /buildChangePayload\(\{ values: changes, effectiveDate: date, expectedVersion \}\)/);                // solo lo que cambia
  assert.match(dialog, /<input\s+id="entity-action-date"[\s\S]*?type="date"/);
  assert.match(dialog, /useState\(""\)/);
});

test("campos versionados en la correccion: bloqueados con explicacion; la clave no se modifica", () => {
  const form = source("components/DynamicRecordForm.tsx");

  assert.match(form, /La clave de negocio no se puede modificar\./);
  assert.match(form, /usa «Nueva vigencia»/);
  assert.match(form, /if \(lockReason\(field\)\) \{\s*continue;/);                                                         // jamas en el cuerpo
  assert.match(form, /disabled=\{locked !== null\}/);
  assert.match(form, /data-correction-note/);
});

// ------------------------------------------------------------------ 8) baja / reingreso / eliminar
test("dar de baja: pide fecha y explica que no elimina; reingreso conserva la entidad", () => {
  const dialog = source("components/EntityActionDialog.tsx");

  assert.match(dialog, /No elimina el historial: el registro deja de aparecer como vigente después de esa fecha\./);
  assert.match(dialog, /Fecha de baja \(último día vigente\)/);
  assert.match(dialog, /con el mismo registro \(no se crea uno nuevo\)/);
  assert.match(dialog, /variant=\{kind === "close" \? "dangerSolid" : "primary"\}/);
  assert.doesNotMatch(dialog, /Crear nuevo/);
});

test("no hay eliminacion fisica en historico y el rechazo se explica", () => {
  const table = source("components/RecordsTable.tsx");
  const actions = table.match(/function HistoricRowActions[\s\S]*$/)[0];

  assert.doesNotMatch(actions, /Eliminar|DeleteRecord|Trash/);
  assert.match(actions, /Dar de baja/);
  assert.match(TEMPORAL_MESSAGES.TEMPORAL_DELETE_NOT_ALLOWED, /Dar de baja/);
});

// ------------------------------------------------------------------ 9) correccion y permisos
test("permisos: escribir = editor; corregir una version cerrada = administrar catalogo; configurar = administrar campos", () => {
  assert.equal(canEditRecords("VIEWER"), false);
  assert.equal(canEditRecords("EDITOR"), true);
  assert.equal(canManageCatalog("EDITOR"), false);
  assert.equal(canManageCatalog("ADMIN"), true);
  assert.equal(canManageFields("EDITOR"), false);
  assert.equal(canManageFields("ADMIN"), true);

  const drawer = source("components/EntityHistoryDrawer.tsx");

  assert.match(drawer, /Boolean\(version\.registro_id\) && canWrite && \(status !== "cerrada" \|\| canCorrectClosed\)/);
  assert.match(drawer, /Solo lectura/);
  assert.match(drawer, /canWrite && \(canChangeEntity\(state\)/);                                                           // sin permiso no hay acciones

  const table = source("components/RecordsTable.tsx");

  assert.match(table, /canCorrectClosed=\{canManage\}/);
  assert.match(table, /canWrite=\{showEdit\}/);
});

// ------------------------------------------------------------------ 10) errores TEMPORAL_*
test("todos los codigos temporales tienen mensaje funcional estable", () => {
  for (const code of Object.values(TEMPORAL_CODES)) {
    assert.equal(typeof TEMPORAL_MESSAGES[code], "string", code);
    assert.ok(TEMPORAL_MESSAGES[code].length > 10, code);
    assert.doesNotMatch(TEMPORAL_MESSAGES[code], /\[object|undefined|TEMPORAL_/, code);
  }

  for (const required of [
    "TEMPORAL_VERSION_CONFLICT", "TEMPORAL_VERSION_REQUIRED", "TEMPORAL_INVALID_EFFECTIVE_DATE", "TEMPORAL_ALREADY_CLOSED", "TEMPORAL_CONFIGURATION_IMMUTABLE", "TEMPORAL_ENTITY_EXISTS",
    "TEMPORAL_IMPORT_DUPLICATE_KEY", "TEMPORAL_IMPORT_RESERVED_COLUMN", "TEMPORAL_IMPORT_MISSING_KEY", "TEMPORAL_IMPORT_INVALID_ROWS", "TEMPORAL_IMPORT_TOO_LARGE", "TEMPORAL_IMPORT_NOT_SUPPORTED",
    "TEMPORAL_EXPORT_MODE_INVALID", "TEMPORAL_SERIALIZATION_CONFLICT",
  ]) {
    assert.ok(Object.values(TEMPORAL_CODES).includes(required), required);
  }
});

test("el mensaje sale del CODIGO, nunca del texto del servidor", () => {
  const failure = parseTemporalFailure(409, { detail: { code: "TEMPORAL_ENTITY_EXISTS", message: "texto cualquiera del servidor" } });

  assert.equal(failure.message, TEMPORAL_MESSAGES.TEMPORAL_ENTITY_EXISTS);
  assert.equal(failure.code, "TEMPORAL_ENTITY_EXISTS");
  assert.equal(failure.kind, "rejection");
});

test("version obsoleta (stale) y conflicto de serializacion son distintos y ninguno es validacion", () => {
  const stale = parseTemporalFailure(409, { detail: { code: "TEMPORAL_VERSION_CONFLICT", message: "x" } });
  const serial = parseTemporalFailure(409, { detail: { code: "TEMPORAL_SERIALIZATION_CONFLICT", message: "x" } });

  assert.equal(stale.kind, "stale");
  assert.equal(serial.kind, "serialization");
  assert.notEqual(stale.message, serial.message);
  assert.equal(serial.message, "La operación coincidió con otro cambio. Intenta nuevamente.");
  assert.equal(needsReload(stale), true);          // se recarga la entidad y se pide revisar
  assert.equal(needsReload(serial), false);        // reintentable tal cual
  assert.equal(needsReload(parseTemporalFailure(404, { detail: { code: "TEMPORAL_ENTITY_NOT_FOUND" } })), true);
  assert.equal(needsReload(parseTemporalFailure(400, { detail: { code: "TEMPORAL_INVALID_EFFECTIVE_DATE" } })), false);
  assert.equal(parseTemporalFailure(409, { detail: { code: "TEMPORAL_VIEW_STALE" } }).kind, "view-stale");
});

test("rechazos sin codigo temporal: texto, validacion de FastAPI, 5xx y cuerpo vacio nunca muestran [object Object]", () => {
  assert.equal(parseTemporalFailure(403, { detail: "Sin permiso" }).message, "Sin permiso");
  assert.equal(parseTemporalFailure(422, { detail: [{ loc: ["body"] }] }).message, "Los datos enviados no son válidos.");
  assert.equal(parseTemporalFailure(500, null).message, "Ocurrió un error inesperado. Intenta de nuevo.");
  assert.equal(parseTemporalFailure(400, null, "No se pudo").message, "No se pudo");
  assert.equal(parseTemporalFailure(400, { detail: { message: "Campo no permitido" } }).message, "Campo no permitido");
  assert.equal(parseTemporalFailure(400, { detail: { code: "OTRO", message: "m" } }).code, null);

  for (const body of [{ detail: { code: "X" } }, { detail: {} }, {}, "texto", 3]) {
    assert.doesNotMatch(parseTemporalFailure(400, body).message, /object/i);
  }
});

test("detalle de importacion: filas y errores por fila", () => {
  const failure = parseTemporalFailure(400, { detail: { code: "TEMPORAL_IMPORT_DUPLICATE_KEY", message: "x", rows: [4, 9] } });

  assert.deepEqual(failure.rows, [4, 9]);
  assert.equal(rowsText(failure.rows), "filas 4, 9");
  assert.equal(rowsText([3]), "fila 3");
  assert.equal(rowsText([]), "");
  assert.equal(rowsText([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]), "filas 1, 2, 3, 4, 5, 6, 7, 8 y 2 más");

  const invalid = parseTemporalFailure(400, { detail: { code: "TEMPORAL_IMPORT_INVALID_ROWS", errors: ["Fila 2: x", "Fila 3: y"], error_count: 7 } });

  assert.deepEqual(invalid.errors, ["Fila 2: x", "Fila 3: y"]);
  assert.equal(invalid.errorCount, 7);
});

// ------------------------------------------------------------------ 11) operaciones: loader, doble envio, version obsoleta
test("las operaciones mantienen el loader real, bloquean el doble envio y no cierran a media operacion", () => {
  const dialog = source("components/EntityActionDialog.tsx");

  assert.match(dialog, /<LoadingOverlay active=\{submitting\}/);
  assert.match(dialog, /if \(submitting\) \{\s*return;\s*\}/);                                                              // segundo envio ignorado
  assert.match(dialog, /loading=\{submitting\}/);
  assert.match(dialog, /disabled=\{submitting\}/);
  assert.match(dialog, /busy=\{submitting\}\s*onClose=\{\(\) => unsaved\.request\(onClose\)\}/);                                                            // Escape / fondo bloqueados
  assert.doesNotMatch(dialog, /setTimeout|setInterval/);                                                                     // sin temporizadores artificiales

  const drawer = source("components/EntityHistoryDrawer.tsx");

  assert.doesNotMatch(drawer, /setTimeout|setInterval/);
  assert.match(drawer, /<LoadingOverlay active=\{loading\}/);
});

test("version obsoleta: no se sobrescribe, se recarga el historial y se pide revisar", () => {
  const dialog = source("components/EntityActionDialog.tsx");

  assert.match(dialog, /if \(needsReload\(result\.failure\)\) \{[\s\S]*?onReload\(result\.failure\)\);/);
  assert.match(dialog, /expectedVersion,\s*$/m);

  const drawer = source("components/EntityHistoryDrawer.tsx");

  assert.match(drawer, /function handleReload\(failure: TemporalFailure\) \{[\s\S]*?void reload\(\);/);
  assert.match(drawer, /tone: "warning", text: failure\.message/);
  assert.match(drawer, /expectedVersion=\{state\.expectedVersion\}/);                                                       // version real del backend
});

test("la serializacion deja el dialogo abierto con el mensaje para reintentar", () => {
  const dialog = source("components/EntityActionDialog.tsx");

  assert.match(dialog, /setError\(result\.failure\.message\)/);
});

// ------------------------------------------------------------------ 12) valores de formulario
test("captura de valores: tipos estrictos, vacios a null, obligatorios", () => {
  const text = { nombre_campo: "A", etiqueta: "Agencia", tipo: "STRING" };
  const int = { nombre_campo: "N", etiqueta: "Edad", tipo: "INT64" };
  const bool = { nombre_campo: "B", etiqueta: "Activo", tipo: "BOOL" };

  assert.deepEqual(parseFieldText(text, ""), { ok: true, value: null });
  assert.deepEqual(parseFieldText(text, "Hermosillo"), { ok: true, value: "Hermosillo" });
  assert.deepEqual(parseFieldText(int, "30"), { ok: true, value: 30 });
  assert.equal(parseFieldText(int, "3.5").ok, false);
  assert.deepEqual(parseFieldText(bool, "true"), { ok: true, value: true });
  assert.deepEqual(parseFieldText(bool, "false"), { ok: true, value: false });
  assert.equal(parseFieldText({ ...text, obligatorio: true }, " ").ok, false);
  assert.equal(parseFieldText(text, "x".repeat(121)).ok, false);

  assert.deepEqual(parseAll([text, int], { A: "x", N: "5" }), { ok: true, values: { A: "x", N: 5 } });
  assert.equal(parseAll([text, int], { A: "x", N: "z" }).ok, false);

  assert.equal(textOf("BOOL", true), "true");
  assert.equal(textOf("STRING", null), "");
  assert.equal(textOf("INT64", 7), "7");
  assert.equal(displayValue(null), "—");
  assert.equal(displayValue(false), "No");
  assert.equal(displayValue(0), "0");
});

// ------------------------------------------------------------------ 13) importacion
test("importacion historica: limite de 5,000 filas visible, fecha comun obligatoria, solo entidades nuevas", () => {
  assert.equal(V.HISTORIC_IMPORT_MAX_ROWS, 5000);
  assert.equal(V.MSG_HISTORIC_IMPORT_LIMIT, "Máximo 5,000 filas por importación histórica");
  assert.match(V.MSG_HISTORIC_IMPORT_ONLY_NEW, /Solo se crearán entidades nuevas/);

  assert.equal(V.importDateError(""), V.MSG_EFFECTIVE_REQUIRED);
  assert.equal(V.importDateError("1989-12-31") !== null, true);
  assert.equal(V.importDateError("2101-01-01") !== null, true);
  assert.equal(V.importDateError("1990-01-01"), null);
  assert.equal(V.importDateError("2100-12-31"), null);

  const form = source("components/ImportRecordsForm.tsx");

  assert.match(form, /uploadData\.append\("fecha_efectiva", effectiveDate\)/);
  assert.match(form, /useState\(""\)/);
  assert.match(form, /MSG_HISTORIC_IMPORT_LIMIT/);
  assert.match(form, /MSG_HISTORIC_IMPORT_ONLY_NEW/);
  assert.match(form, /\{historic \? \(\s*<SectionCard title="3\. Fecha efectiva"/);                                              // en historico: fecha, no duplicados

  // En historico no se ofrece actualizar, upsert ni deteccion de duplicados.
  const historicBranch = form.match(/\{historic \? \(\s*<SectionCard title="3\. Fecha efectiva"[\s\S]*?\) : \(/)[0];

  assert.doesNotMatch(historicBranch, /on_duplicate|Actualizarlo|key_fields/);
  assert.match(form, /if \(historic\) \{\s*uploadData\.append\("fecha_efectiva"/);
  assert.match(form, /!historic && onDuplicate === "update" && review\.registros_a_actualizar > 0/);
  assert.match(form, /<LoadingOverlay active=\{saving && pendingFile === null\}/);
  assert.match(form, /\(result\.duplicados \?\? \[\]\)/);                                                                    // la respuesta historica no trae estas listas
});

test("importar: errores de importacion temporales con filas y detalle", () => {
  const form = source("components/ImportRecordsForm.tsx");

  assert.match(form, /readTemporalFailure\(response, "No se pudo importar el archivo"\)/);
  assert.match(form, /rowsText\(failure\.rows\)/);
  assert.match(form, /setErrorDetails\(failure\.errors\)/);
});

test("crear un catalogo desde archivo nunca crea un historico", () => {
  const form = source("components/NewCatalogForm.tsx");
  const importFile = form.slice(form.indexOf("/catalogs/import-file") - 1200, form.indexOf("/catalogs/import-file") + 200);

  assert.doesNotMatch(importFile, /modo_vigencia|vigenciaMode|effectiveMode/);
});

// ------------------------------------------------------------------ 14) exportacion
test("exportacion: Estado actual por omision y Historial completo explicito", () => {
  assert.equal(V.DEFAULT_EXPORT_SCOPE, "actual");
  assert.deepEqual(V.EXPORT_SCOPE_LABELS, { actual: "Estado actual", bajas: "Bajas actuales", historico: "Historial completo" });
  // Exportar sigue a la tabla; el historial completo solo si se elige a propósito.
  assert.deepEqual(["actual", "todos", "bajas"].map((scope) => V.exportScopeFor(scope, "actual")), ["actual", "actual", "bajas"]);
  assert.equal(V.exportScopeFor("bajas", "historico"), "historico");
  assert.equal(V.exportVigenciaParam(true, "actual"), "actual");
  assert.equal(V.exportVigenciaParam(true, "historico"), "historico");
  assert.equal(V.exportVigenciaParam(false, "historico"), null);          // un catalogo actual exporta exactamente como antes
  assert.match(V.EXPORT_SCOPE_HELP.historico, /versiones anteriores/);
  assert.match(V.EXPORT_SCOPE_HELP.historico, /programadas/);
  assert.match(V.EXPORT_SCOPE_HELP.historico, /_vigencia_hasta/);

  const button = source("components/ExportButton.tsx");

  assert.match(button, /useState<ExportScope>\(DEFAULT_EXPORT_SCOPE\)/);
  assert.match(button, /params\.set\("vigencia", vigencia\)/);
  assert.match(button, /\{historic && scopeOptions\.length > 1 && \(\s*<fieldset/);
  assert.match(button, /seesHistory \? \(\["historico"\] as const\) : \[\]/);
  assert.match(button, /readTemporalFailure\(response, "No se pudo exportar"\)/);
});

// ------------------------------------------------------------------ 15) no migracion, no APV
test("H-D no toca la migracion de catalogos actuales", () => {
  for (const file of ["lib/catalogVigencia.ts", "lib/temporalErrors.ts", "lib/temporalApi.ts", "components/EntityHistoryDrawer.tsx", "components/EntityActionDialog.tsx", "components/VigenciaConfigPanel.tsx"]) {
    assert.doesNotMatch(source(file), /nis_apv|raw_catalogos|backfill|migrar/i, file);
  }
});
