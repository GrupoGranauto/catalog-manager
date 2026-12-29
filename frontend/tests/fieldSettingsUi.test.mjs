// Fase 2, Paso F: Informacion del campo vs Configuracion adicional, interruptor Obligatorio, edicion y eliminacion con loaders, y senal de campos protegidos (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { emptyDraft } from "../src/lib/calculatedFields.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));
const count = (text, needle) => text.split(needle).length - 1;
const html = (element) => renderToStaticMarkup(element);

const edit = await loadTsx("@/lib/fieldEdit");
const protectionLib = await loadTsx("@/lib/imageProtection");
const builder = await loadTsx("@/lib/fieldBuilder");
const { default: Switch } = await loadTsx("@/components/ui/Switch");
const { default: FieldAdditionalSettings, AdvancedFieldSettings, MSG_REQUIRED_HELP } = await loadTsx("@/components/FieldAdditionalSettings");
const { FieldProtectionBadge, FieldProtectionNotice } = await loadTsx("@/components/ui/FieldProtection");
const { default: CatalogFieldEditor } = await loadTsx("@/components/CatalogFieldEditor");

const { buildEditPayload, submitFieldEdit, submitFieldDelete } = edit;
const { fieldProtection, isDeleteProtected } = protectionLib;

function collect(node, predicate, found = []) {
  if (Array.isArray(node)) {
    node.forEach((child) => collect(child, predicate, found));
  } else if (node && typeof node === "object" && node.props) {
    if (predicate(node)) {
      found.push(node);
    }

    collect(node.props.children, predicate, found);
  }

  return found;
}

const ok = { ok: true, status: 200, json: async () => ({ status: "ok" }) };
const fail = (detail, status = 409) => ({ ok: false, status, json: async () => (detail === undefined ? {} : { detail }) });

// --- Switch (Obligatorio) -------------------------------------------------------------------------------------------------

test("Switch: boton con role=switch, aria-checked, etiqueta enlazada y ayuda como descripcion", () => {
  const off = html(createElement(Switch, { id: "obl", checked: false, onChange: () => {}, label: "Obligatorio", description: "Ayuda" }));
  const on = html(createElement(Switch, { id: "obl", checked: true, onChange: () => {}, label: "Obligatorio" }));

  assert.match(off, /<button id="obl" type="button" role="switch" aria-checked="false" aria-describedby="obl-description"/);
  assert.match(off, /<label for="obl"[^>]*>Obligatorio<\/label>/);
  assert.match(off, /<p id="obl-description"[^>]*>Ayuda<\/p>/);
  assert.match(on, /aria-checked="true"/);
  assert.match(on, /data-state="on"/);
  assert.doesNotMatch(on, /aria-describedby/, "sin ayuda no hay descripcion");
  assert.doesNotMatch(off, /type="checkbox"/, "no es un checkbox crudo");
});

test("Switch: un clic cambia el valor (checked invertido) y con disabled queda bloqueado", () => {
  const changes = [];
  const tree = Switch({ id: "obl", checked: false, onChange: (value) => changes.push(value), label: "Obligatorio" });
  const button = collect(tree, (node) => node.type === "button")[0];

  button.props.onClick();
  assert.deepEqual(changes, [true]);

  const checked = collect(Switch({ id: "obl", checked: true, onChange: (value) => changes.push(value), label: "x" }), (node) => node.type === "button")[0];

  checked.props.onClick();
  assert.deepEqual(changes, [true, false]);

  const disabled = html(createElement(Switch, { id: "obl", checked: false, onChange: () => {}, label: "Obligatorio", disabled: true }));

  assert.match(disabled, /<button[^>]*disabled=""/);
});

// --- Configuracion adicional ----------------------------------------------------------------------------------------------

const settings = (props = {}) => html(createElement(FieldAdditionalSettings, { requiredId: "obligatorio", calculated: false, obligatorio: false, onObligatorioChange: () => {}, ...props }));

test("Configuracion adicional: Obligatorio como interruptor con su ayuda, y la configuracion avanzada cerrada y secundaria", () => {
  const markup = settings();

  assert.match(markup, /role="switch"[^>]*aria-checked="false"/);
  assert.match(markup, />Obligatorio</);
  assert.match(markup, new RegExp(MSG_REQUIRED_HELP));
  assert.match(markup, /<details[^>]*>/);
  assert.doesNotMatch(markup, /<details[^>]*open/);
  assert.match(markup, /Configuración avanzada/);
  assert.match(markup, /\(próximamente\)/);
  assert.match(markup, /data-slot="advanced-settings"/);
  assert.match(markup, /Todavía no hay nada que configurar\./);
});

test("Configuracion adicional: un campo normal cambia Obligatorio; un calculado lo conserva apagado y bloqueado", () => {
  const changes = [];
  const normal = FieldAdditionalSettings({ requiredId: "obligatorio", calculated: false, obligatorio: true, onObligatorioChange: (value) => changes.push(value) });
  const normalSwitch = collect(normal, (node) => node.props && node.props.id === "obligatorio")[0];

  assert.equal(normalSwitch.props.checked, true);
  assert.equal(normalSwitch.props.disabled, false);
  normalSwitch.props.onChange(false);
  assert.deepEqual(changes, [false]);

  const calculated = settings({ calculated: true, obligatorio: true });

  assert.match(calculated, /aria-checked="false"/, "aunque llegue true, un calculado se muestra apagado");
  assert.match(calculated, /<button[^>]*disabled=""/);
  assert.match(calculated, /Los campos calculados no se capturan manualmente\. No es obligatorio\./);

  const locked = settings({ disabled: true });

  assert.match(locked, /<button[^>]*disabled=""/);
});

test("Configuracion adicional: no contiene lo esencial del campo y admite otras opciones y la proteccion", () => {
  const markup = settings({ protection: { reason: "image_field_required", message: "Es el unico campo de imagen." }, children: createElement("p", null, "OPCION_EXTRA") });

  assert.doesNotMatch(markup, /Nombre interno|Etiqueta visible|Tipo resultante|id="tipo/);
  assert.match(markup, /OPCION_EXTRA/);
  assert.ok(markup.indexOf("OPCION_EXTRA") > markup.indexOf("Obligatorio"));
  assert.ok(markup.indexOf("Campo protegido") > markup.indexOf("OPCION_EXTRA"));
  assert.ok(markup.indexOf("Configuración avanzada") > markup.indexOf("Campo protegido"));
  assert.doesNotMatch(settings(), /Campo protegido/);
});

test("Configuracion avanzada: preparada para crecer sin agregar opciones todavia (historial, objetivos)", () => {
  assert.match(html(createElement(AdvancedFieldSettings, null, createElement("p", null, "FUTURA_OPCION"))), /data-slot="advanced-settings"[^>]*>.*FUTURA_OPCION/);
  assert.doesNotMatch(html(createElement(AdvancedFieldSettings)), /vigencia|identificador estable|hist[oó]rico/i, "sin placeholders de logica que aun no existe");
});

// --- crear: Informacion del campo / Configuracion adicional --------------------------------------------------------------------

const row = (extra = {}) => ({ ...builder.emptyRow(1, 1), nombre_campo: "NUM", etiqueta: "Num", ...extra });
const editorMarkup = (r, props = {}) => html(createElement(CatalogFieldEditor, { row: r, position: 1, fields: [], calculatedEnabled: true, onChange: () => {}, ...props }));

test("crear: Informacion del campo (modalidad, nombre, etiqueta, tipo) va antes y Configuracion adicional (Obligatorio, avanzada) despues, sin duplicar datos", () => {
  const markup = editorMarkup(row());
  const info = markup.indexOf("Información del campo");
  const extra = markup.indexOf("Configuración adicional");

  assert.ok(info > 0 && extra > info);

  for (const essential of ["Modalidad", 'id="nombre-1"', 'id="etiqueta-1"', 'id="tipo-1"']) {
    const at = markup.indexOf(essential);

    assert.ok(at > info && at < extra, `${essential} va en Informacion del campo`);
  }

  assert.ok(markup.indexOf('id="obligatorio-1"') > extra, "Obligatorio va en Configuracion adicional");
  assert.equal(count(markup, "Obligatorio</label>"), 1);
  assert.equal(count(markup, 'id="nombre-1"'), 1);
});

test("crear: un campo calculado agrega su bloque de formula entre las dos secciones y conserva la regla de Obligatorio", () => {
  const markup = editorMarkup(row({ kind: "calculated", draft: emptyDraft("AGE") }));

  assert.ok(markup.indexOf("Información del campo") < markup.indexOf("Edad desde fecha"));
  assert.ok(markup.indexOf("Edad desde fecha") < markup.indexOf("Configuración adicional"));
  assert.match(markup, /<button[^>]*id="obligatorio-1"[^>]*aria-checked="false"[^>]*disabled=""/);
});

// --- editar: payload y resultados -----------------------------------------------------------------------------------------

const base = { isCalculated: false, etiqueta: "Etiqueta", currentOrden: 2, currentTipo: "STRING", selectedTipo: "INT64", obligatorio: true, typeLock: "free", formulaChanged: false, draft: emptyDraft("AGE"), fields: [] };

test("payload de un campo normal: etiqueta, tipo, obligatorio y el orden ACTUAL (no se captura); con el tipo bloqueado se envia el actual", () => {
  assert.deepEqual(buildEditPayload(base), { payload: { etiqueta: "Etiqueta", tipo: "INT64", obligatorio: true, orden: 2 } });
  assert.equal(buildEditPayload({ ...base, typeLock: "locked" }).payload.tipo, "STRING");
  assert.equal(buildEditPayload({ ...base, currentOrden: 7 }).payload.orden, 7, "el backend sigue recibiendo `orden`, pero siempre el que ya tiene");
});

test("editar etiqueta, obligatorio o tipo no cambia la posicion del campo", () => {
  for (const changes of [{ etiqueta: "Otra" }, { obligatorio: false }, { selectedTipo: "DATE" }, { etiqueta: "x", obligatorio: false, selectedTipo: "BOOL" }]) {
    assert.equal(buildEditPayload({ ...base, ...changes }).payload.orden, base.currentOrden, JSON.stringify(changes));
  }
});

test("payload de un calculado: etiqueta y orden (y la formula solo si cambio); nunca tipo ni obligatorio", () => {
  const draft = { ...emptyDraft("AGE"), source: "nac" };
  const fields = [{ campo_id: "nac", nombre_campo: "NAC", etiqueta: "n", tipo: "DATE", activo: true }];

  assert.deepEqual(buildEditPayload({ ...base, isCalculated: true }), { payload: { etiqueta: "Etiqueta", orden: 2 } });
  assert.deepEqual(buildEditPayload({ ...base, isCalculated: true, formulaChanged: true, draft, fields }), { payload: { etiqueta: "Etiqueta", orden: 2, calculo: { v: 1, op: "AGE", args: [{ field: "nac" }] } } });
  assert.match(buildEditPayload({ ...base, isCalculated: true, formulaChanged: true, draft: emptyDraft("AGE"), fields }).error, /Campo origen/);
});

test("editar: una formula cambiada e incompleta nunca llega al servidor", async () => {
  let calls = 0;
  const result = await submitFieldEdit({ ...base, isCalculated: true, formulaChanged: true }, async () => (calls += 1) && ok);

  assert.equal(result.outcome, "invalid");
  assert.equal(calls, 0);
});

test("editar: solo se confirma el exito cuando el backend responde ok", async () => {
  const bodies = [];
  const saved = await submitFieldEdit(base, async (payload) => { bodies.push(payload); return ok; });

  assert.deepEqual(saved, { outcome: "saved" });
  assert.equal(bodies.length, 1);

  for (const response of [fail("Ya existe un campo con el orden 3 en este catalogo"), fail(undefined, 500)]) {
    assert.equal((await submitFieldEdit(base, async () => response)).outcome, "failed");
  }
});

test("editar: errores con su mensaje real; 409 de estructura pide recargar y no se reintenta", async () => {
  const text = await submitFieldEdit(base, async () => fail("Ya existe un campo con el orden 3 en este catalogo"));

  assert.deepEqual(text, { outcome: "failed", message: "Ya existe un campo con el orden 3 en este catalogo", reload: false });

  let calls = 0;
  const conflict = await submitFieldEdit(base, async () => (calls += 1) && fail({ code: "FIELD_STRUCTURE_CONFLICT", message: "La estructura esta siendo modificada." }));

  assert.deepEqual(conflict, { outcome: "failed", message: "La estructura esta siendo modificada.", reload: true });
  assert.equal(calls, 1);

  assert.equal((await submitFieldEdit(base, async () => fail({ code: "FIELD_STRUCTURE_CONTROL_MISSING", message: "Sin control." }, 500))).message, "Sin control.");
  assert.equal((await submitFieldEdit(base, async () => fail(undefined, 500))).message, edit.MSG_UPDATE_FAILED);
  assert.equal((await submitFieldEdit(base, async () => fail({ message: "No tienes permiso" }, 403))).message, "No tienes permiso");
  assert.deepEqual(await submitFieldEdit(base, async () => { throw new Error("Failed to fetch"); }), { outcome: "failed", message: "Failed to fetch", reload: false });
  assert.equal((await submitFieldEdit(base, async () => { throw "x"; })).message, edit.MSG_UNEXPECTED_ERROR);
});

// --- editar: formulario ---------------------------------------------------------------------------------------------------

test("el formulario de edicion repite la estructura del de creacion: Informacion, Formula (calculados) y Configuracion adicional, sin campo de orden", () => {
  const form = source("components/EditCatalogFieldForm.tsx");
  const info = form.indexOf('title="Información del campo"');
  const formula = form.indexOf('title="Fórmula"');
  const extra = form.indexOf('title="Configuración adicional"');

  assert.ok(info > 0 && formula > info && extra > formula);
  assert.match(form, /<FieldAdditionalSettings/);
  assert.doesNotMatch(form, /label="Orden"|name="orden"|id="orden"|type="number"|setOrden/, "el orden se administra solo desde la lista reordenable");
  assert.ok(form.indexOf('id="nombre_campo_actual"') < extra && form.indexOf('id="etiqueta"') < extra && form.indexOf('id="tipo"') < extra);
  assert.doesNotMatch(form, /type="checkbox"/, "Obligatorio ya no es un checkbox crudo");
});

test("el formulario de edicion guarda con loader real, bloquea el doble envio y no muestra exito antes del backend", () => {
  const form = source("components/EditCatalogFieldForm.tsx");

  assert.match(form, /if \(busy\.current \|\| saved \|\| !fieldProblems\.validate\(\)\) \{\s*return;\s*\}/);
  assert.match(form, /busy\.current = true;[\s\S]*?finally \{\s*busy\.current = false;\s*setSaving\(false\);/);
  assert.match(form, /<LoadingButton type="submit" icon=\{<Save className="h-4 w-4" aria-hidden="true" \/>\} loading=\{saving\} loadingLabel="Guardando cambios\.\.\." disabled=\{saved\}>/);
  assert.match(form, /<LoadingOverlay active=\{saving\} label="Guardando cambios\.\.\."/);
  assert.match(form, /const result = await submitFieldEdit\(/);
  assert.ok(form.indexOf("setSaved(true)") > form.indexOf('result.outcome === "saved"'), "el exito solo tras la confirmacion");
  assert.match(form, /Cambios guardados\./);
  assert.match(form, /setError\(result\.message\)/);
  assert.doesNotMatch(form, /setTimeout|setInterval/);
  assert.match(form, /disabled=\{typeLock === "locked" \|\| locked\}/, "el tipo bloqueado sigue bloqueado");
  assert.match(form, /protection=\{protection\}/);
});

// --- eliminar -------------------------------------------------------------------------------------------------------------

test("eliminar: solo se confirma con la respuesta del backend; un 409 trae su mensaje real", async () => {
  assert.deepEqual(await submitFieldDelete(async () => ok), { outcome: "deleted" });
  assert.deepEqual(await submitFieldDelete(async () => fail("No se puede eliminar el ultimo campo de imagen.")), { outcome: "failed", message: "No se puede eliminar el ultimo campo de imagen." });
  assert.deepEqual(await submitFieldDelete(async () => fail({ code: "dependency", message: "Lo usan los campos calculados EDAD." })), { outcome: "failed", message: "Lo usan los campos calculados EDAD." });
  assert.equal((await submitFieldDelete(async () => fail(undefined, 500))).message, edit.MSG_DELETE_FAILED);
  assert.deepEqual(await submitFieldDelete(async () => { throw new Error("Failed to fetch"); }), { outcome: "failed", message: "Failed to fetch" });
  assert.equal((await submitFieldDelete(async () => { throw 1; })).message, edit.MSG_UNEXPECTED_ERROR);
});

test("el boton de eliminar confirma, muestra «Eliminando campo...», bloquea el doble clic y deja el error visible", () => {
  const button = source("components/DeleteCatalogFieldButton.tsx");

  assert.match(button, /<ConfirmDialog[\s\S]*?loading=\{deleting\}\s*loadingLabel="Eliminando campo\.\.\."/);
  assert.match(button, /if \(busy\.current\) \{\s*return;\s*\}/);
  assert.match(button, /busy\.current = true;[\s\S]*?finally \{\s*busy\.current = false;\s*setDeleting\(false\);/);
  assert.match(button, /method: "DELETE"/);

  const success = button.match(/if \(result\.outcome === "deleted"\) \{[\s\S]*?return;\s*\}/)[0];

  assert.match(success, /setConfirmOpen\(false\)/);
  assert.match(success, /refreshAndWait\(\)/);
  assert.match(success, /if \(!\(await refreshed\)\) \{\s+markVisibleDataPending\(staleKey\);/, "el turno no se suelta antes de la lectura nueva");
  assert.match(source("lib/useGuardedAction.ts"), /startTransition\(\(\) => router\.refresh\(\)\)/);
  assert.match(source("lib/useGuardedAction.ts"), /if \(!mounted\.current\) \{\s+router\.refresh\(\);\s+return Promise\.resolve\(true\);/, "una fila desmontada no retiene el turno");
  assert.match(success, /TABLE_CHANGED_EVENT/);
  assert.doesNotMatch(button.replace(success, ""), /TABLE_CHANGED_EVENT\)\)/, "el aviso de estructura solo tras el exito");
  assert.match(button, /setError\(result\.message\)/);
  assert.match(button, /\{error && \(\s*<Alert tone="danger"[^>]*>\s*\{error\}/, "el error se muestra dentro del dialogo");
  assert.doesNotMatch(button, /setTimeout|setInterval/);
});

test("el dialogo de confirmacion no se cierra mientras carga (Escape, fondo y Cancelar) y usa el boton de carga", () => {
  const dialog = source("components/ui/ConfirmDialog.tsx");

  assert.match(dialog, /if \(!loadingRef\.current\) \{\s*onCancelRef\.current\(\);\s*\}/);
  assert.match(dialog, /onClick=\{loading \? undefined : onCancel\}/);
  assert.match(dialog, /onClick=\{onCancel\}\s*disabled=\{loading\}/);
  assert.match(dialog, /<LoadingButton[\s\S]*?loading=\{loading\}\s*loadingLabel=\{loadingLabel && shortLoadingLabel\(loadingLabel\)\}\s*loadingName=\{loadingLabel\}/);
});

// --- campos protegidos ----------------------------------------------------------------------------------------------------

const catalog = { permite_imagenes: true, campo_nombre_imagen: "FOTO_NOMBRE" };
const f = (campo_id, nombre_campo, tipo) => ({ campo_id, nombre_campo, tipo, activo: true });
const FIELDS = [f("a", "FOTO_NOMBRE", "STRING"), f("b", "FOTO", "IMAGEN"), f("c", "NOMBRE", "STRING")];

test("la proteccion visual refleja exactamente la que ya existe: mismos campos que no se pueden eliminar", () => {
  for (const field of FIELDS) {
    assert.equal(fieldProtection(catalog, FIELDS, field) !== null, isDeleteProtected(catalog, FIELDS, field), field.nombre_campo);
  }

  assert.equal(fieldProtection(catalog, FIELDS, FIELDS[0]).reason, "image_name_field_required");
  assert.equal(fieldProtection(catalog, FIELDS, FIELDS[1]).reason, "image_field_required");
  assert.equal(fieldProtection(catalog, FIELDS, FIELDS[1]).requiredType, "IMAGEN");
  assert.equal(fieldProtection(catalog, FIELDS, FIELDS[0]).requiredType, undefined);
  assert.equal(fieldProtection(catalog, FIELDS, FIELDS[2]), null);
  assert.equal(fieldProtection({ permite_imagenes: false }, FIELDS, FIELDS[1]), null, "sin imagenes no se protege nada");
});

test("senal visual: candado y «Protegido» con el motivo; el aviso muestra el tipo requerido si lo hay", () => {
  const badge = html(createElement(FieldProtectionBadge, { protection: fieldProtection(catalog, FIELDS, FIELDS[1]) }));
  const notice = html(createElement(FieldProtectionNotice, { protection: fieldProtection(catalog, FIELDS, FIELDS[1]) }));
  const naming = html(createElement(FieldProtectionNotice, { protection: fieldProtection(catalog, FIELDS, FIELDS[0]) }));

  assert.match(badge, /lucide-lock/);
  assert.match(badge, />Protegido</);
  assert.match(badge, /data-tooltip="Es el único campo de imagen/);
  assert.match(notice, /role="note"/);
  assert.match(notice, /Campo protegido: no se puede eliminar\./);
  assert.match(notice, /Tipo requerido: Imagen/);
  assert.doesNotMatch(naming, /Tipo requerido/);
});

test("la lista de campos muestra la senal y sigue ocultando Eliminar; la edicion recibe la proteccion", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");
  const table = source("components/CatalogFieldsTable.tsx");
  const editPage = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/[campoId]/edit/page.tsx");

  assert.match(page, /protection: combinedFieldProtection\(schema\.catalog, fields, field\)/);
  assert.match(table, /<FieldProtectionBadge protection=\{field\.protection\} \/>/);
  assert.match(table, /\{!field\.protection && \(\s*<RowActionButtons[\s\S]*?<DeleteCatalogFieldButton/);
  assert.match(editPage, /protection=\{combinedFieldProtection\(schema\.catalog,/);
  assert.doesNotMatch(source("lib/imageProtection.ts"), /fetch\(|authFetch/, "solo representacion: sin reglas ni solicitudes nuevas");
});

test("un campo protegido contra eliminacion SI se puede mover: la proteccion no es una posicion fija", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /NO es una posicion fija/);
  assert.doesNotMatch(table, /protection\)?[^\n]*(disabled|draggable)/, "ningun control de orden depende de la proteccion");
});
