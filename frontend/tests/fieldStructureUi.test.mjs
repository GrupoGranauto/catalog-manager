// Fase 2, Paso E: errores estables de estructura, reordenamiento (logica, panel de campos existentes) y loaders del lote (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));
const count = (text, needle) => text.split(needle).length - 1;

const errors = await loadTsx("@/lib/structureErrors");
const order = await loadTsx("@/lib/fieldOrder");
const { default: LoadingOverlay } = await loadTsx("@/components/ui/LoadingOverlay");
const { default: MoveButtons } = await loadTsx("@/components/ui/MoveButtons");

const { parseStructureFailure } = errors;
const { buildReorderBody, canMove, dropOn, hasOrderChanges, idsByOrder, loadedKey, moveById, moveItem, reconcileOrder, sameSequence, submitReorder } = order;

const fail = (detail, status = 409) => ({ ok: false, status, json: async () => ({ detail }) });

// --- errores estables -----------------------------------------------------------------------------------------------------

test("FIELD_STRUCTURE_CONFLICT, FIELD_ORDER_CONFLICT y control ausente son tres casos distintos", () => {
  const structure = parseStructureFailure(409, { detail: { code: "FIELD_STRUCTURE_CONFLICT", message: "En uso.", errors: [{ code: "FIELD_STRUCTURE_CONFLICT", message: "En uso." }] } });
  const ordering = parseStructureFailure(409, { detail: { code: "FIELD_ORDER_CONFLICT", message: "Cambio el orden." } });
  const missing = parseStructureFailure(500, { detail: { code: "FIELD_STRUCTURE_CONTROL_MISSING", message: "Sin control." } });

  assert.deepEqual(structure, { kind: "structure-conflict", message: "En uso." });
  assert.deepEqual(ordering, { kind: "order-conflict", message: "Cambio el orden." });
  assert.deepEqual(missing, { kind: "control-missing", message: "Sin control." });
});

test("un conflicto manda sobre cualquier otro problema de la lista", () => {
  const body = { detail: { code: "FIELD_NAME_INVALID", message: "x", errors: [{ code: "FIELD_NAME_INVALID", message: "x", client_id: "c1" }, { code: "FIELD_STRUCTURE_CONFLICT", message: "y" }] } };

  assert.equal(parseStructureFailure(409, body).kind, "structure-conflict");
});

test("los errores con codigo conservan client_id, campo y mensaje; el primero va en `detail` y todos en `errors`", () => {
  const failure = parseStructureFailure(400, { detail: { code: "FIELD_LABEL_INVALID", message: "a", client_id: "c1", field: "etiqueta", errors: [
    { code: "FIELD_LABEL_INVALID", message: "a", client_id: "c1", field: "etiqueta" },
    { code: "FIELD_TYPE_UNSUPPORTED", message: "b", client_id: "c2", field: "tipo" },
  ] } });

  assert.equal(failure.kind, "issues");
  assert.deepEqual(failure.issues, [{ code: "FIELD_LABEL_INVALID", message: "a", client_id: "c1", field: "etiqueta" }, { code: "FIELD_TYPE_UNSUPPORTED", message: "b", client_id: "c2", field: "tipo" }]);
  assert.equal(failure.message, "a");

  const headOnly = parseStructureFailure(404, { detail: { code: "FIELD_NOT_FOUND", message: "no existe", campo_id: "x" } });

  assert.deepEqual(headOnly.issues, [{ code: "FIELD_NOT_FOUND", message: "no existe", campo_id: "x" }]);
});

test("detalle de texto, objeto sin codigo o cuerpo vacio: mensaje real o generico, nunca [object Object]", () => {
  assert.deepEqual(parseStructureFailure(403, { detail: "No tienes permiso" }), { kind: "global", message: "No tienes permiso", status: 403 });
  assert.deepEqual(parseStructureFailure(403, { detail: { message: "Sin acceso" } }), { kind: "global", message: "Sin acceso", status: 403 });

  for (const body of [{}, null, undefined, "x", { detail: { raro: true } }, { detail: "" }]) {
    const failure = parseStructureFailure(500, body);

    assert.equal(failure.kind, "global");
    assert.equal(failure.message, errors.MSG_REQUEST_FAILED);
  }
});

// --- orden: logica pura ---------------------------------------------------------------------------------------------------

test("mover, subir, bajar y soltar; en los bordes o fuera de rango no cambia nada", () => {
  assert.deepEqual(moveItem(["a", "b", "c"], 0, 2), ["b", "c", "a"]);
  assert.deepEqual(moveItem(["a", "b", "c"], 1, 1), ["a", "b", "c"]);
  assert.deepEqual(moveItem(["a", "b", "c"], 5, 0), ["a", "b", "c"]);
  assert.deepEqual(moveById(["a", "b", "c"], "b", -1), ["b", "a", "c"]);
  assert.deepEqual(moveById(["a", "b", "c"], "a", -1), ["a", "b", "c"]);
  assert.deepEqual(moveById(["a", "b", "c"], "c", 1), ["a", "b", "c"]);
  assert.deepEqual(moveById(["a", "b", "c"], "zz", 1), ["a", "b", "c"]);
  assert.deepEqual(dropOn(["a", "b", "c"], "c", "a"), ["c", "a", "b"]);
  assert.deepEqual(dropOn(["a", "b", "c"], "a", "zz"), ["a", "b", "c"]);
  assert.equal(canMove(3, 0, -1), false);
  assert.equal(canMove(3, 2, 1), false);
  assert.equal(canMove(3, 1, 1), true);
});

const LOADED = [{ campo_id: "b", orden: 2 }, { campo_id: "a", orden: 1 }, { campo_id: "d", orden: 6 }, { campo_id: "c", orden: 3 }];

test("el estado cargado se ordena por `orden` (con huecos) y la clave cambia si el servidor entrega otro", () => {
  assert.deepEqual(idsByOrder(LOADED), ["a", "b", "c", "d"]);
  assert.equal(loadedKey(LOADED), "a:1|b:2|c:3|d:6");
  assert.notEqual(loadedKey(LOADED), loadedKey([...LOADED, { campo_id: "e", orden: 7 }]));
  assert.equal(loadedKey(LOADED), loadedKey([...LOADED].reverse()), "el orden de llegada no importa");
});

test("PUT order: expected = estado cargado (con sus huecos) y fields = permutacion exacta 1..n del estado editado", () => {
  const body = buildReorderBody(LOADED, ["d", "a", "c", "b"]);

  assert.deepEqual(body.expected, [{ campo_id: "a", orden: 1 }, { campo_id: "b", orden: 2 }, { campo_id: "c", orden: 3 }, { campo_id: "d", orden: 6 }]);
  assert.deepEqual(body.fields, [{ campo_id: "d", orden: 1 }, { campo_id: "a", orden: 2 }, { campo_id: "c", orden: 3 }, { campo_id: "b", orden: 4 }]);
});

test("sin cambios no hay nada que guardar; con huecos, normalizar 1..n no cuenta como cambio de posicion", () => {
  assert.equal(hasOrderChanges(LOADED, ["a", "b", "c", "d"]), false);
  assert.equal(hasOrderChanges(LOADED, ["b", "a", "c", "d"]), true);
  assert.equal(sameSequence(["a"], ["a"]), true);
});

test("tras recargar se conserva el orden local de lo que sigue existiendo y lo nuevo va al final", () => {
  assert.deepEqual(reconcileOrder(["c", "a", "b"], ["a", "b", "c", "n"]), ["c", "a", "b", "n"]);
  assert.deepEqual(reconcileOrder(["c", "a", "b"], ["a", "c"]), ["c", "a"], "lo que desaparecio se quita");
});

// --- guardado del orden (una sola solicitud) ------------------------------------------------------------------------------

test("sin cambios no se envia ninguna solicitud", async () => {
  let calls = 0;
  const result = await submitReorder(LOADED, ["a", "b", "c", "d"], async () => (calls += 1) && { ok: true, json: async () => ({}) });

  assert.deepEqual(result, { outcome: "nothing-to-save" });
  assert.equal(calls, 0);
});

test("varios movimientos locales = UNA sola solicitud con expected y fields", async () => {
  const bodies = [];
  const result = await submitReorder(LOADED, ["d", "a", "c", "b"], async (body) => {
    bodies.push(body);

    return { ok: true, status: 200, json: async () => ({ status: "ok", fields: body.fields, view: { status: "not_required" } }) };
  });

  assert.equal(bodies.length, 1);
  assert.deepEqual(Object.keys(bodies[0]), ["expected", "fields"]);
  assert.equal(result.outcome, "saved");
  assert.deepEqual(result.confirmed.map((item) => [item.campo_id, item.orden]), [["d", 1], ["a", 2], ["c", 3], ["b", 4]], "nuevo expected = lo confirmado");
  assert.deepEqual(result.view, { status: "not_required" });
});

test("FIELD_ORDER_CONFLICT: conflicto de pantalla desactualizada (descarta lo local); no reintenta", async () => {
  let calls = 0;
  const result = await submitReorder(LOADED, ["b", "a", "c", "d"], async () => (calls += 1) && fail({ code: "FIELD_ORDER_CONFLICT", message: "Cambio." }));

  assert.deepEqual(result, { outcome: "conflict", kind: "order", message: "Cambio." });
  assert.equal(calls, 1);
});

test("FIELD_STRUCTURE_CONFLICT: otra operacion en curso (conserva lo local); no reintenta", async () => {
  let calls = 0;
  const result = await submitReorder(LOADED, ["b", "a", "c", "d"], async () => (calls += 1) && fail({ code: "FIELD_STRUCTURE_CONFLICT", message: "En uso." }));

  assert.deepEqual(result, { outcome: "conflict", kind: "structure", message: "En uso." });
  assert.equal(calls, 1);
});

test("un campo que ya no existe se trata como pantalla desactualizada; otros errores se muestran tal cual", async () => {
  const gone = await submitReorder(LOADED, ["b", "a", "c", "d"], async () => fail({ code: "FIELD_NOT_FOUND", message: "No existe.", campo_id: "d" }, 404));

  assert.equal(gone.kind, "order");

  const missing = await submitReorder(LOADED, ["b", "a", "c", "d"], async () => fail({ code: "FIELD_STRUCTURE_CONTROL_MISSING", message: "Sin control." }, 500));

  assert.deepEqual(missing, { outcome: "error", message: "Sin control." });

  const network = await submitReorder(LOADED, ["b", "a", "c", "d"], async () => { throw new Error("Failed to fetch"); });

  assert.deepEqual(network, { outcome: "error", message: "Failed to fetch" });
});

// --- componentes ----------------------------------------------------------------------------------------------------------

test("LoadingOverlay: solo cubre su contenido, con el mensaje del proceso y el estado ocupado", () => {
  const idle = renderToStaticMarkup(createElement(LoadingOverlay, { active: false, label: "Creando campos..." }, createElement("p", null, "contenido")));

  assert.match(idle, /contenido/);
  assert.doesNotMatch(idle, /Creando campos|data-loading-overlay|aria-busy/);

  const busy = renderToStaticMarkup(createElement(LoadingOverlay, { active: true, label: "Creando campos...", description: "Puede tardar varios segundos." }, createElement("p", null, "contenido")));

  assert.match(busy, /aria-busy="true"/);
  assert.match(busy, /contenido/);
  assert.match(busy, /role="status"/);
  assert.match(busy, /Creando campos\.\.\./);
  assert.match(busy, /Puede tardar varios segundos\./);
  assert.match(busy, /data-loading-overlay="true"/);
});

test("MoveButtons: subir y bajar con nombre accesible, deshabilitados en los bordes y con `disabled`", () => {
  const props = { id: "a", label: "CAMPO_A", total: 3, onMove: () => {} };
  const first = renderToStaticMarkup(createElement(MoveButtons, { ...props, index: 0 }));
  const middle = renderToStaticMarkup(createElement(MoveButtons, { ...props, index: 1 }));
  const locked = renderToStaticMarkup(createElement(MoveButtons, { ...props, index: 1, disabled: true }));

  assert.match(first, /<button[^>]*disabled=""[^>]*aria-label="Mover CAMPO_A arriba"/);
  assert.doesNotMatch(first.match(/<button[^>]*aria-label="Mover CAMPO_A abajo"[^>]*>/)[0], /sdisabled=""/);
  assert.equal(count(middle, 'disabled=""'), 0);
  assert.equal(count(locked, 'disabled=""'), 2);
  assert.match(middle, /data-move-id="a"[^>]*data-move-dir="-1"/);
});

// --- panel de orden de los campos existentes ------------------------------------------------------------------------------

test("el panel persiste con UN PUT a /fields/order via submitReorder: sin PUT individuales, sin swaps y sin temporizadores", () => {
  const panel = source("components/FieldOrderPanel.tsx");

  assert.match(panel, /await submitReorder\(expected, ids,/);
  assert.match(panel, /`\$\{API_URL\}\/catalogs\/\$\{catalogId\}\/fields\/order`/);
  assert.match(panel, /method: "PUT"/);
  assert.equal(count(panel, "authFetch("), 1, "una sola solicitud");
  assert.doesNotMatch(panel, /fields\/\$\{|setTimeout|setInterval/);
});

test("el panel mueve solo estado local, no guarda sin cambios y bloquea mientras guarda", () => {
  const panel = source("components/FieldOrderPanel.tsx");

  assert.match(panel, /onMove: \(id, direction: MoveDirection\) => setIds\(\(current\) => moveById\(current, id, direction\)\)/);
  assert.match(panel, /onDrop: \(from, to\) => setIds\(\(current\) => dropOn\(current, from, to\)\)/);
  assert.match(panel, /if \(busy\.current \|\| !dirty\) \{\s*return;\s*\}/);
  assert.match(panel, /<LoadingButton loading=\{saving\} loadingLabel="Guardando orden\.\.\." disabled=\{!dirty\} onClick=\{save\}>/);
  assert.match(panel, /<LoadingOverlay active=\{saving\} label="Guardando orden\.\.\."/);
  assert.match(panel, /disabled: saving/);
  assert.match(panel, /disabled=\{!dirty \|\| saving\} className=\{btnSecondary\}/);
});

test("en conflicto el panel recarga: descarta lo local solo si la pantalla estaba desactualizada y nunca reintenta", () => {
  const panel = source("components/FieldOrderPanel.tsx");
  const conflict = panel.match(/if \(result\.outcome === "conflict"\) \{[\s\S]*?return;\s*\}/)[0];

  assert.match(conflict, /if \(result\.kind === "order"\) \{\s*setIds\(idsByOrder\(expected\)\);\s*\}/);
  assert.match(conflict, /router\.refresh\(\)/);
  assert.doesNotMatch(conflict, /submitReorder|save\(\)/);
  assert.match(panel, /El orden de los campos cambió desde que abriste esta pantalla/);
  assert.match(panel, /tus cambios de orden siguen aquí/);
});

test("tras guardar, lo confirmado es el nuevo expected y se muestra el aviso de la vista pendiente", () => {
  const panel = source("components/FieldOrderPanel.tsx");

  assert.match(panel, /setExpected\(result\.confirmed\);\s*setIds\(idsByOrder\(result\.confirmed\)\);/);
  assert.match(panel, /viewNotice\(result\.view as BatchView\)/);
  assert.match(panel, /Orden guardado\./);
  assert.match(panel, /Cambios sin guardar\./);
  assert.match(panel, /if \(seenKey !== key\) \{/);
});

test("la pagina de campos muestra el panel solo con MANAGE_FIELDS y con dos o mas campos", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.match(page, /\{fields\.length > 1 && \(\s*<Can organizationId=\{organizationId\} capability="MANAGE_FIELDS">\s*<FieldOrderPanel/);
  assert.ok(page.indexOf("<FieldOrderPanel") < page.indexOf("<table"));
});

test("el gesto de arrastre usa HTML5 nativo (sin dependencias nuevas)", () => {
  const hook = source("lib/useListReorder.ts");
  const pkg = JSON.parse(read(new URL("../package.json", import.meta.url)));

  assert.match(hook, /onDragStart/);
  assert.match(hook, /dataTransfer/);
  assert.equal(Object.keys(pkg.dependencies).some((name) => /dnd|sortable|drag/i.test(name)), false);
});
