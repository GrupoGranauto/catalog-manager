// Fase 2, Paso E: errores estables de estructura, reordenamiento (logica, panel de campos existentes) y loaders del lote (`npm test`).
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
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

// --- lista unica de campos existentes (reordenable) -----------------------------------------------------------------------------

test("el orden se administra en la MISMA lista de campos: no hay un panel de orden separado", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.match(page, /<CatalogFieldsTable/);
  assert.doesNotMatch(page, /FieldOrderPanel|<table/);
  assert.equal(existsSync(new URL("../src/components/FieldOrderPanel.tsx", import.meta.url)), false);
});

test("la lista persiste con UN PUT a /fields/order via submitReorder: sin PUT individuales, sin swaps y sin temporizadores", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /await submitReorder\(expected, ids,/);
  assert.match(table, /`\$\{API_URL\}\/catalogs\/\$\{catalogId\}\/fields\/order`/);
  assert.match(table, /method: "PUT"/);
  assert.equal(count(table, "authFetch("), 1, "una sola solicitud");
  assert.equal(count(table, 'method: "PUT"'), 1, "sin PUT individuales");
  assert.doesNotMatch(table, /setTimeout|setInterval/);
});

test("mover es local: el asa arma el arrastre, hay flechas accesibles, y no se guarda sin cambios ni mientras guarda", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /data-drag-handle="true"/);
  assert.match(table, /title="Arrastrar para cambiar el orden"/);
  assert.match(table, /onMouseDown=\{\(\) => !saving && setArmedId\(id\)\}/);
  assert.match(table, /draggable: armedId === id/);
  assert.match(table, /<MoveButtons/);
  assert.match(table, /const next = moveById\(ids, id, direction\);\s*setIds\(next\);/);
  assert.match(table, /const next = dropOn\(ids, from, to\);\s*setIds\(next\);/);
  assert.match(table, /if \(busy\.current \|\| !dirty\) \{\s*return;\s*\}/);
  assert.match(table, /<LoadingButton icon=\{<Save className="h-4 w-4" aria-hidden="true" \/>\} loading=\{saving\} loadingLabel="Guardando orden\.\.\." disabled=\{!dirty\} onClick=\{save\}>/);
  assert.match(table, /<LoadingOverlay active=\{saving\} label="Guardando orden\.\.\."/);
  assert.match(table, /disabled: saving \|\| !canManage/);
  assert.match(table, /disabled=\{saving\}\s*onMove/);
  assert.match(table, /disabled=\{!dirty \|\| saving\} className=\{btnSecondary\}/);
});

test("la lista muestra la POSICION (1..n), nunca el numero guardado, y cada fila anuncia su posicion", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /<span aria-hidden="true">\{index \+ 1\}<\/span>/);
  assert.match(table, /<span aria-hidden="true" className="mr-1\.5 text-xs font-normal text-muted sm:hidden">\s*\{index \+ 1\}\./, "en movil la posicion es un prefijo del nombre");
  assert.match(table, /, posición \{index \+ 1\} de \{total\}/);
  assert.doesNotMatch(table, /\{field\.orden\}/);
  assert.match(table, /movido a la posición \$\{position\} de \$\{nextIds\.length\}\./);
  assert.match(table, /<p role="status" aria-live="polite" className="sr-only">/);
});

test("estados del orden: sin cambios, cambios sin guardar y guardado", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /Cambios de orden sin guardar/);
  assert.match(table, /Orden guardado/);
  assert.match(table, /Descartar cambios/);
  assert.match(table, /Arrastra una fila por su asa o usa las flechas para cambiar el orden\./);
});

test("FIELD_ORDER_CONFLICT: informa, recarga, descarta lo local y no sobrescribe ni reintenta", () => {
  const table = source("components/CatalogFieldsTable.tsx");
  const conflict = table.match(/if \(result\.outcome === "conflict"\) \{[\s\S]*?return;\s*\}/)[0];

  assert.match(conflict, /if \(result\.kind === "order"\) \{\s*setIds\(idsByOrder\(expected\)\);\s*\}/);
  assert.match(conflict, /router\.refresh\(\)/);
  assert.doesNotMatch(conflict, /submitReorder|save\(\)/);
  assert.match(table, /El orden de los campos cambió mientras estabas editando\./);
});

test("FIELD_STRUCTURE_CONFLICT: conserva el orden local, recarga y pide reintentar (sin retry automatico)", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /tus cambios de orden siguen aquí\. Revísalos y vuelve a guardar\./);
  assert.equal(count(table, "await submitReorder("), 1, "un solo envio por accion del usuario");
});

test("tras guardar, lo confirmado es el nuevo expected y se actualiza la lista", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /setExpected\(result\.confirmed\);\s*setIds\(idsByOrder\(result\.confirmed\)\);/);
  assert.match(table, /viewNotice\(result\.view as BatchView\)/);
  assert.match(table, /if \(seenKey !== key\) \{/);
});

test("solo quien administra campos ve el asa, las flechas y las acciones; el resto ve la lista de solo lectura", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /const canManage = can\(useRole\(organizationId\), "MANAGE_FIELDS"\);/);
  assert.equal(count(table, "{canManage && ("), 4, "columna del asa, celda del asa, columna Acciones y su celda... mas la barra de guardado");
  assert.match(table, /const rowProps = canManage/);
});

test("interaccion de referencia: Campo 4 a la posicion 2 y guardar conserva ese orden como nuevo expected", async () => {
  const loadedState = [1, 2, 3, 4].map((n) => ({ campo_id: `c${n}`, orden: n }));
  const visible = dropOn(["c1", "c2", "c3", "c4"], "c4", "c2");

  assert.deepEqual(visible, ["c1", "c4", "c2", "c3"]);
  assert.deepEqual(buildReorderBody(loadedState, visible).fields, [{ campo_id: "c1", orden: 1 }, { campo_id: "c4", orden: 2 }, { campo_id: "c2", orden: 3 }, { campo_id: "c3", orden: 4 }]);

  const result = await submitReorder(loadedState, visible, async (body) => ({ ok: true, status: 200, json: async () => ({ status: "ok", fields: body.fields }) }));

  assert.equal(result.outcome, "saved");
  assert.deepEqual(idsByOrder(result.confirmed), ["c1", "c4", "c2", "c3"], "la UI conserva el orden confirmado");
  assert.equal(hasOrderChanges(result.confirmed, visible), false, "ya no hay cambios pendientes");
});

test("al eliminar quedan huecos en el servidor: la UI muestra 1..n y el siguiente guardado normaliza", () => {
  const withGaps = [{ campo_id: "a", orden: 1 }, { campo_id: "b", orden: 3 }, { campo_id: "c", orden: 7 }];

  assert.equal(hasOrderChanges(withGaps, ["a", "b", "c"]), false, "sin mover nada no se pide al usuario corregir numeros");
  assert.deepEqual(buildReorderBody(withGaps, ["b", "a", "c"]).fields.map((item) => item.orden), [1, 2, 3]);
});

test("regresion hallada con el puntero real: el elemento arrastrado vive en un ref sincrono y dragenter/dragover aceptan el soltar", () => {
  const hook = source("lib/useListReorder.ts");

  // El primer `dragover` llega antes de que React repinte: si dependiera del estado, no se aceptaria el soltar (preventDefault) y el navegador cancelaria el `drop`.
  assert.match(hook, /const dragging = useRef<K \| null>\(null\);/);
  assert.match(hook, /dragging\.current = id;\s*setDragId\(id\);/);
  assert.match(hook, /onDragEnter: \(event: DragEvent<HTMLElement>\) => \{\s*if \(dragging\.current !== null && !disabled\) \{\s*event\.preventDefault\(\);/);
  assert.match(hook, /onDragOver: \(event: DragEvent<HTMLElement>\) => \{\s*if \(dragging\.current === null \|\| disabled\) \{\s*return;\s*\}\s*event\.preventDefault\(\);/);
  assert.match(hook, /const from = dragging\.current;\s*dragging\.current = null;/);
  assert.match(hook, /onDragEnd: \(\) => \{\s*dragging\.current = null;/);
  assert.doesNotMatch(hook.slice(hook.indexOf("onDragOver")), /dragId !== null/, "ningun manejador depende del estado de React");
});

test("el gesto de arrastre usa HTML5 nativo (sin dependencias nuevas)", () => {
  const hook = source("lib/useListReorder.ts");
  const pkg = JSON.parse(read(new URL("../package.json", import.meta.url)));

  assert.match(hook, /onDragStart/);
  assert.match(hook, /dataTransfer/);
  assert.equal(Object.keys(pkg.dependencies).some((name) => /dnd|sortable|drag/i.test(name)), false);
});

test("cierre Fase 2: un error de formula lleva el foco al primer control del bloque del calculo (validacion local y respuesta del servidor)", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /control: "nombre" \| "etiqueta" \| "tipo" \| "formula"/);
  assert.match(form, /focusRequest\.control === "formula" \? `calc-\$\{focusRequest\.id\}-op`/);
  assert.match(form, /invalid\.control === "formula"\) \{\s*requestFocus/);
  assert.match(form, /result\.firstErrorControl === "formula"\)\) \{\s*requestFocus/);
});

test("cierre Fase 2: el nombre de campo se parte en pantallas angostas y las celdas compactas evitan el scroll interno a 375 px", () => {
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /NAME_CELL = `\$\{CELL\} \[overflow-wrap:anywhere\]/);
  assert.match(table, /px-0\.5 py-2 align-middle sm:px-2/);
  assert.match(table, /pl-0 pr-1 sm:px-4/);
});

test("cierre Fase 2: los iconos Lucide de la funcion usan el trazo del sistema y el overlay de carga no lleva sombra (sombras solo en estados interactivos)", () => {
  for (const file of ["components/CatalogFieldsTable.tsx", "components/CatalogFieldList.tsx", "components/CalculatedFormulaEditor.tsx", "components/ui/MoveButtons.tsx", "components/ui/FieldProtection.tsx"]) {
    const text = source(file);
    const icons = text.match(/<(Pencil|CircleAlert|X|Plus|GripVertical|ChevronUp|ChevronDown|Lock) [^>]*\/>/g) ?? [];

    assert.ok(icons.length > 0, file);

    for (const icon of icons) {
      assert.match(icon, /strokeWidth=\{1\.75\}/, `${file}: ${icon}`);
    }
  }

  assert.doesNotMatch(source("components/ui/LoadingOverlay.tsx"), /shadow/);
});
