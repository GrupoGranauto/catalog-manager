// Fase 2, Paso B: constructor de campos maestro-detalle (lista + editor) y guardado secuencial (`npm test`).
// Logica pura de lib/fieldBuilder.ts, HTML renderizado de la lista y el editor, y la conexion del formulario.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { emptyDraft } from "../src/lib/calculatedFields.ts";
import { FIELD_TYPES, FIELD_TYPE_SHORT, fieldTypeLabel, fieldTypeShort } from "../src/lib/fieldTypes.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const builder = await loadTsx("@/lib/fieldBuilder");
const names = await loadTsx("@/lib/fieldNames");
const { default: CatalogFieldList } = await loadTsx("@/components/CatalogFieldList");
const { default: CatalogFieldEditor } = await loadTsx("@/components/CatalogFieldEditor");

const { addRow, buildPayload, canRemoveRow, emptyRow, firstInvalidRow, removeRow, rowProblems, rowSummary, saveRows, updateRow, withKind } = builder;

const html = (element) => renderToStaticMarkup(element);
const count = (text, needle) => text.split(needle).length - 1;

const field = (campo_id, tipo, extra = {}) => ({ campo_id, nombre_campo: campo_id.toUpperCase(), etiqueta: campo_id, tipo, activo: true, ...extra });
const FIELDS = [field("nac", "DATE"), field("nom", "STRING")];

const named = (id, orden, nombre, etiqueta = nombre, extra = {}) => ({ ...emptyRow(id, orden), nombre_campo: nombre, etiqueta, ...extra });

// Recorre un arbol de elementos React (sin renderizarlo) para encontrar botones y sus manejadores.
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

// --- lista y seleccion ---------------------------------------------------------------------------------------------------

test("agregar un campo lo crea vacio, con el siguiente orden libre, y lo deja seleccionado", () => {
  const first = { rows: [emptyRow(1, 4)], selectedId: 1 };
  const second = addRow(first, 4, 2);

  assert.equal(second.rows.length, 2);
  assert.equal(second.selectedId, 2);
  assert.equal(second.rows[1].orden, 5);
  assert.equal(second.rows[1].kind, "normal");
  assert.equal(second.rows[1].nombre_campo, "");
  assert.equal(addRow(second, 4, 3).rows[2].orden, 6, "el orden sigue creciendo");
  assert.equal(first.rows.length, 1, "no muta el estado anterior");
});

test("el siguiente orden parte del mayor entre las filas y los campos del catalogo (como siempre)", () => {
  const state = { rows: [{ ...emptyRow(1, 1), orden: 9 }], selectedId: 1 };

  assert.equal(addRow(state, 3, 2).rows[1].orden, 10);
  assert.equal(addRow({ rows: [{ ...emptyRow(1, 1), orden: 1 }], selectedId: 1 }, 6, 2).rows[1].orden, 6);
});

test("quitar un borrador: si era el seleccionado queda el siguiente, o el anterior si era el ultimo", () => {
  const rows = [emptyRow(1, 1), emptyRow(2, 2), emptyRow(3, 3)];

  assert.equal(removeRow({ rows, selectedId: 2 }, 2).selectedId, 3);
  assert.equal(removeRow({ rows, selectedId: 3 }, 3).selectedId, 2);
  assert.equal(removeRow({ rows, selectedId: 1 }, 1).selectedId, 2);
  assert.deepEqual(removeRow({ rows, selectedId: 2 }, 2).rows.map((row) => row.id), [1, 3]);
});

test("quitar otro borrador no cambia la seleccion", () => {
  const rows = [emptyRow(1, 1), emptyRow(2, 2), emptyRow(3, 3)];
  const next = removeRow({ rows, selectedId: 1 }, 3);

  assert.equal(next.selectedId, 1);
  assert.deepEqual(next.rows.map((row) => row.id), [1, 2]);
});

test("no se quita el unico campo ni uno ya creado en el servidor", () => {
  const single = { rows: [emptyRow(1, 1)], selectedId: 1 };

  assert.equal(canRemoveRow(single.rows, 1), false);
  assert.equal(removeRow(single, 1), single);

  const rows = [{ ...emptyRow(1, 1), status: "done" }, emptyRow(2, 2)];

  assert.equal(canRemoveRow(rows, 1), false, "un campo creado no se elimina desde este flujo");
  assert.equal(canRemoveRow(rows, 2), true);
  assert.equal(removeRow({ rows, selectedId: 1 }, 1).rows.length, 2);
});

test("configurar varios campos y volver al primero no pierde datos", () => {
  let rows = [emptyRow(1, 1), emptyRow(2, 2), emptyRow(3, 3)];

  rows = updateRow(rows, 1, { nombre_campo: "NUM_EMPLEADO", etiqueta: "Num Empleado", tipo: "INT64", obligatorio: true });
  rows = updateRow(rows, 2, { nombre_campo: "FECHA_NAC", etiqueta: "Fecha Nacimiento", tipo: "DATE" });
  rows = updateRow(rows, 3, { nombre_campo: "AGENCIA", etiqueta: "Agencia" });
  rows = updateRow(rows, 1, { etiqueta: "Num. Empleado" });

  assert.deepEqual(
    rows.map((row) => [row.nombre_campo, row.etiqueta, row.tipo, row.obligatorio]),
    [
      ["NUM_EMPLEADO", "Num. Empleado", "INT64", true],
      ["FECHA_NAC", "Fecha Nacimiento", "DATE", false],
      ["AGENCIA", "Agencia", "STRING", false],
    ],
  );
});

test("el resumen de la lista: etiqueta, tipo amigable y modalidad", () => {
  assert.deepEqual(rowSummary(named(1, 1, "NUM", "Num Empleado", { tipo: "INT64" }), FIELDS), { title: "Num Empleado", typeShort: "Entero", kindLabel: "Normal" });
  assert.equal(rowSummary(named(1, 1, "AGENCIA", ""), FIELDS).title, "AGENCIA", "sin etiqueta, el nombre");
  assert.equal(rowSummary(emptyRow(1, 1), FIELDS).title, "Campo sin nombre");

  const calculated = { ...named(2, 2, "EDAD", "Edad"), kind: "calculated", draft: emptyDraft("AGE") };

  assert.deepEqual(rowSummary(calculated, FIELDS), { title: "Edad", typeShort: "Entero", kindLabel: "Calculado" });
  assert.equal(rowSummary({ ...calculated, draft: emptyDraft("ADD") }, FIELDS).typeShort, "Tipo por definir");
});

// --- Normal / Calculado --------------------------------------------------------------------------------------------------

test("pasar a calculado fuerza obligatorio = false y volver a normal conserva la formula", () => {
  const row = { ...named(1, 1, "EDAD", "Edad"), obligatorio: true, draft: { ...emptyDraft("AGE"), source: "nac" } };
  const calculated = withKind(row, "calculated");

  assert.equal(calculated.kind, "calculated");
  assert.equal(calculated.obligatorio, false);
  assert.equal(withKind(calculated, "normal").draft.source, "nac");
  assert.equal(withKind(row, "normal").obligatorio, true, "normal no toca obligatorio");
});

test("el payload de un campo calculado no manda tipo y nunca es obligatorio", () => {
  const row = { ...named(1, 3, " edad ", "Edad"), kind: "calculated", obligatorio: true, tipo: "STRING", draft: { ...emptyDraft("AGE"), source: "nac" } };
  const payload = buildPayload(row);

  assert.equal(payload.nombre_campo, "EDAD");
  assert.equal(payload.obligatorio, false);
  assert.equal(payload.orden, 3);
  assert.deepEqual(payload.calculo, { v: 1, op: "AGE", args: [{ field: "nac" }] });
  assert.equal("tipo" in payload, false);
});

// --- validacion previa ---------------------------------------------------------------------------------------------------

test("sin nombre ni etiqueta, o con un nombre invalido, el campo tiene problemas", () => {
  assert.deepEqual(Object.keys(rowProblems(emptyRow(1, 1), FIELDS)).sort(), ["etiqueta", "nombre"]);
  assert.equal(rowProblems(named(1, 1, "campo espacio", "x"), FIELDS).nombre, names.MSG_NAME_SPACES);
  assert.equal(rowProblems(named(1, 1, "ñandu", "x"), FIELDS).nombre, names.MSG_NAME_CHARS);
  assert.equal(rowProblems(named(1, 1, "NUM_EMPLEADO-2", "Num"), FIELDS).nombre, names.MSG_NAME_CHARS, "el guion ya no se permite en campos nuevos (como el backend)");
  assert.deepEqual(rowProblems(named(1, 1, "NUM_EMPLEADO_2", "Num"), FIELDS), {});
});

test("la regla del nombre coincide con el atributo pattern del editor", () => {
  const pattern = source("components/CatalogFieldEditor.tsx").match(/\bpattern="([^"]*)"/)[1];
  const rule = new RegExp(`^(?:${pattern})$`, "v");

  for (const value of ["ABC", "abc_123", "campo-prueba", "A", "NUM_EMPLEADO", "campo espacio", "campo$", "", "campo.punto", "ñandu"]) {
    assert.equal(rowProblems(named(1, 1, value, "x"), FIELDS).nombre === undefined, rule.test(value), JSON.stringify(value));
  }
});

test("un calculado con la formula incompleta tiene problema de formula", () => {
  const row = { ...named(1, 1, "EDAD", "Edad"), kind: "calculated", draft: emptyDraft("AGE") };

  assert.match(rowProblems(row, FIELDS).formula, /Campo origen/);
  assert.equal(rowProblems({ ...row, draft: { ...emptyDraft("AGE"), source: "nac" } }, FIELDS).formula, undefined);
});

test("se revisan todas las filas pendientes (no solo la visible) y se salta lo ya creado", () => {
  const rows = [{ ...emptyRow(1, 1), status: "done" }, named(2, 2, "OK", "Ok"), emptyRow(3, 3), emptyRow(4, 4)];
  const invalid = firstInvalidRow(rows, FIELDS);

  assert.equal(invalid.row.id, 3);
  assert.ok(invalid.problems.nombre);
  assert.equal(firstInvalidRow([named(1, 1, "A", "a"), named(2, 2, "B", "b")], FIELDS), null);
  assert.equal(firstInvalidRow([{ ...emptyRow(1, 1), status: "done" }], FIELDS), null);
});

// --- guardado secuencial -------------------------------------------------------------------------------------------------

const okResponse = { ok: true, json: async () => ({}) };
const failResponse = (detail, status = 400) => ({ ok: false, status, json: async () => (detail ? { detail } : {}) });

function recorder(rows) {
  const state = new Map(rows.map((row) => [row.id, { ...row }]));

  return {
    state,
    onStatus: (id, changes) => state.set(id, { ...state.get(id), ...changes }),
    rows: () => [...state.values()],
  };
}

test("guarda un POST por campo, en el orden de la lista, esperando a que termine el anterior", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B"), named(3, 3, "C")];
  const log = [];
  const { onStatus, state } = recorder(rows);

  const result = await saveRows(
    rows,
    FIELDS,
    async (payload) => {
      log.push(`start:${payload.nombre_campo}`);
      await new Promise((resolve) => setImmediate(resolve));
      log.push(`end:${payload.nombre_campo}`);

      return okResponse;
    },
    onStatus,
  );

  assert.deepEqual(result, { outcome: "completed" });
  assert.deepEqual(log, ["start:A", "end:A", "start:B", "end:B", "start:C", "end:C"]);
  assert.ok([...state.values()].every((row) => row.status === "done"));
});

test("se detiene en el primer error: el resto no se envia y el campo queda con el detalle del servidor", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B"), named(3, 3, "C")];
  const posted = [];
  const { onStatus, state } = recorder(rows);

  const result = await saveRows(
    rows,
    FIELDS,
    async (payload) => {
      posted.push(payload.nombre_campo);

      return payload.nombre_campo === "B" ? failResponse("Ya existe un campo con el nombre 'B' en este catalogo") : okResponse;
    },
    onStatus,
  );

  assert.deepEqual(result, { outcome: "stopped", failedId: 2 });
  assert.deepEqual(posted, ["A", "B"]);
  assert.equal(state.get(1).status, "done");
  assert.equal(state.get(2).status, "error");
  assert.match(state.get(2).error, /Ya existe un campo/);
  assert.equal(state.get(3).status, "idle");
});

test("los campos ya creados no se reenvian al reintentar", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B"), named(3, 3, "C")];
  const posted = [];
  let failB = true;
  const recorded = recorder(rows);
  const post = async (payload) => {
    posted.push(payload.nombre_campo);

    return payload.nombre_campo === "B" && failB ? failResponse("boom") : okResponse;
  };

  await saveRows(recorded.rows(), FIELDS, post, recorded.onStatus);
  failB = false;
  const retry = await saveRows(recorded.rows(), FIELDS, post, recorded.onStatus);

  assert.deepEqual(posted, ["A", "B", "B", "C"], "A no se vuelve a enviar");
  assert.deepEqual(retry, { outcome: "completed" });
});

test("si todo esta creado no hay nada que guardar", async () => {
  const rows = [{ ...named(1, 1, "A"), status: "done" }];
  let calls = 0;

  const result = await saveRows(rows, FIELDS, async () => (calls += 1) && okResponse, () => {});

  assert.deepEqual(result, { outcome: "nothing-to-save" });
  assert.equal(calls, 0);
});

test("errores sin detalle o de red muestran un mensaje y detienen el guardado", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B")];

  const noDetail = recorder(rows);

  await saveRows(rows, FIELDS, async () => failResponse(), noDetail.onStatus);
  assert.equal(noDetail.state.get(1).error, builder.MSG_CREATE_FAILED);
  assert.equal(noDetail.state.get(2).status, "idle");

  const network = recorder(rows);

  await saveRows(rows, FIELDS, async () => { throw new Error("Failed to fetch"); }, network.onStatus);
  assert.equal(network.state.get(1).error, "Failed to fetch");

  const weird = recorder(rows);

  await saveRows(rows, FIELDS, async () => { throw "x"; }, weird.onStatus);
  assert.equal(weird.state.get(1).error, builder.MSG_UNEXPECTED);
});

test("una formula incompleta nunca llega al servidor", async () => {
  const rows = [{ ...named(1, 1, "EDAD", "Edad"), kind: "calculated", draft: emptyDraft("AGE") }];
  let calls = 0;
  const { onStatus, state } = recorder(rows);

  const result = await saveRows(rows, FIELDS, async () => (calls += 1) && okResponse, onStatus);

  assert.deepEqual(result, { outcome: "stopped", failedId: 1 });
  assert.equal(calls, 0);
  assert.match(state.get(1).error, /Campo origen/);
});

// --- lista (HTML) --------------------------------------------------------------------------------------------------------

const calcRow = { ...named(3, 3, "EDAD", "Edad"), kind: "calculated", draft: emptyDraft("AGE") };
const listRows = [named(1, 1, "NUM", "Num Empleado", { tipo: "STRING", obligatorio: true }), named(2, 2, "NAC", "Fecha Nacimiento", { tipo: "DATE" }), calcRow];
const list = (props = {}) => CatalogFieldList({ rows: listRows, fields: FIELDS, selectedId: 2, onSelect: () => {}, onAdd: () => {}, onRemove: () => {}, ...props });

test("la lista muestra el total y cada campo con etiqueta, tipo y modalidad", () => {
  const markup = html(list());

  assert.match(markup, /Campos a crear \(3\)/);
  assert.match(markup, />Num Empleado</);
  assert.match(markup, /Texto · Normal · Obligatorio/);
  assert.match(markup, /Fecha · Normal/);
  assert.match(markup, /Entero · Calculado/);
  assert.match(markup, /Agregar campo/);
});

test("solo el campo seleccionado esta marcado como actual y no hay asa de arrastre (el reordenamiento aun no existe)", () => {
  const markup = html(list());

  assert.equal(count(markup, 'aria-current="true"'), 1);
  assert.match(markup, /<li class="flex items-stretch bg-primary-soft"><button[^>]*aria-current="true"/);
  assert.equal(count(markup, "lucide-grip-vertical"), 0, "nada sugiere que se pueda arrastrar");
  assert.doesNotMatch(markup, /draggable/);
});

test("la lista marca los campos con algo que revisar aunque no esten seleccionados", () => {
  const markup = html(list({ invalidIds: [1, 3] }));

  assert.equal(count(markup, "Revisar"), 2);
  assert.doesNotMatch(html(list()), /Revisar/);

  // Un campo con error del servidor muestra "Error", no "Revisar".
  const failed = html(list({ rows: [{ ...listRows[0], status: "error", error: "x" }, listRows[1]], invalidIds: [1, 2] }));

  assert.equal(count(failed, "Revisar"), 1);
  assert.equal(count(failed, "Error</span>"), 1);
});

test("al hacer clic en un campo se selecciona; agregar y quitar avisan al contenedor", () => {
  const picked = [];
  const removed = [];
  let added = 0;
  const tree = list({ onSelect: (id) => picked.push(id), onAdd: () => (added += 1), onRemove: (id) => removed.push(id) });
  const buttons = collect(tree, (node) => node.type === "button");
  const select = buttons.filter((node) => String(node.props.className).includes("text-left"));
  const remove = buttons.filter((node) => String(node.props["aria-label"] ?? "").startsWith("Quitar"));
  const add = buttons.find((node) => JSON.stringify(node.props.children).includes("Agregar campo"));

  assert.equal(select.length, 3);
  select[0].props.onClick();
  select[2].props.onClick();
  assert.deepEqual(picked, [1, 3]);

  assert.equal(remove.length, 3);
  remove[1].props.onClick();
  assert.deepEqual(removed, [2]);

  add.props.onClick();
  assert.equal(added, 1);
});

test("un solo campo no se puede quitar, y uno ya creado tampoco; el estado se ve en la lista", () => {
  const single = html(list({ rows: [listRows[0]], selectedId: 1 }));

  assert.doesNotMatch(single, /Quitar/);

  const mixed = html(list({ rows: [{ ...listRows[0], status: "done" }, { ...listRows[1], status: "error", error: "x" }, { ...listRows[2], status: "saving" }] }));

  assert.equal(count(mixed, 'aria-label="Quitar'), 2, "solo los dos que aun no se crearon");
  assert.doesNotMatch(mixed, /aria-label="Quitar Num Empleado/);
  assert.match(mixed, /Creado/);
  assert.match(mixed, /Error/);
  assert.match(mixed, /Guardando\.\.\./);
});

test("durante el guardado la lista no deja agregar ni quitar", () => {
  const markup = html(list({ disabled: true }));

  assert.match(markup, /<button[^>]*disabled=""[^>]*>\s*<svg[^>]*lucide-plus/);
  const removes = markup.match(/<button[^>]*aria-label="Quitar[^>]*>/g) ?? [];

  assert.equal(removes.length, 3);
  assert.ok(removes.every((button) => /\sdisabled=""/.test(button)));
});

// --- editor (HTML) -------------------------------------------------------------------------------------------------------

const editor = (row, props = {}) => html(createElement(CatalogFieldEditor, { row, position: 1, fields: FIELDS, calculatedEnabled: true, onChange: () => {}, ...props }));

test("el editor muestra los datos del campo seleccionado", () => {
  const markup = editor(named(1, 1, "NUM_EMPLEADO", "Num Empleado", { tipo: "INT64" }));

  assert.match(markup, /value="NUM_EMPLEADO"/);
  assert.match(markup, /value="Num Empleado"/);
  assert.match(markup, /<option value="INT64" selected="">Entero \(INT64\)<\/option>/);
  assert.match(markup, /Nombre interno/);
  assert.match(markup, /Etiqueta visible/);
});

test("los tipos se muestran con nombre amigable y se envia el tipo real; Decimal es NUMERIC y no existe FLOAT64", () => {
  const markup = editor(emptyRow(1, 1));

  for (const label of ["Texto (STRING)", "Entero (INT64)", "Decimal (NUMERIC)", "Sí / No (BOOL)", "Fecha (DATE)", "Fecha y hora (DATETIME)", "Timestamp (TIMESTAMP)"]) {
    assert.ok(markup.includes(`>${label}</option>`), label);
  }

  assert.doesNotMatch(markup, /FLOAT64/);
  assert.equal(count(markup, "<option"), FIELD_TYPES.length);
  assert.equal(fieldTypeLabel("NUMERIC"), "Decimal (NUMERIC)");
  assert.equal(fieldTypeShort("BOOL"), "Sí / No");
  assert.equal(fieldTypeLabel("RARO"), "RARO");
  assert.deepEqual(Object.keys(FIELD_TYPE_SHORT).sort(), [...FIELD_TYPES].sort());
});

test("Normal/Calculado usa SegmentedControl detras de la bandera", () => {
  const on = editor(emptyRow(1, 1));

  assert.match(on, /role="radiogroup"/);
  assert.match(on, /aria-labelledby="kind-label-1"/);
  assert.match(on, /id="kind-label-1"[^>]*>Modalidad</);
  assert.equal(count(on, 'role="radio"'), 2);
  assert.match(on, /<button[^>]*role="radio"[^>]*aria-checked="true"[^>]*>Normal</);
  assert.doesNotMatch(on, /type="radio"/);

  const off = editor(emptyRow(1, 1), { calculatedEnabled: false });

  assert.doesNotMatch(off, /radiogroup/);
});

test("el campo calculado conserva el editor de formulas, el tipo resultante de solo lectura y no es obligatorio", () => {
  const row = { ...named(1, 1, "EDAD", "Edad"), kind: "calculated", draft: { ...emptyDraft("AGE"), source: "nac" } };
  const markup = editor(row);

  assert.match(markup, /Edad desde fecha/);
  // El tipo resultante (solo lectura) lo muestra el bloque del calculo; el editor no lo repite arriba.
  assert.equal(count(markup, "Tipo resultante"), 1);
  assert.match(markup, /value="INT64"/);
  assert.match(markup, /<input id="obligatorio-1" type="checkbox" disabled=""/);
  assert.match(markup, /Los campos calculados no se capturan manualmente\./);
  assert.match(markup, /<button[^>]*role="radio"[^>]*aria-checked="true"[^>]*>Calculado</);
  assert.doesNotMatch(markup, /<select id="tipo-1"/);
});

test("los errores de validacion salen junto al control afectado", () => {
  const markup = editor(emptyRow(1, 1), { problems: { nombre: builder.MSG_NAME_REQUIRED, etiqueta: builder.MSG_LABEL_REQUIRED } });

  assert.match(markup, /Escribe el nombre del campo\./);
  assert.match(markup, /Escribe la etiqueta visible\./);
  assert.equal(count(markup, 'aria-invalid="true"'), 2);
  assert.doesNotMatch(editor(emptyRow(1, 1)), /aria-invalid="/);

  const calc = { ...named(1, 1, "EDAD", "Edad"), kind: "calculated", draft: emptyDraft("AGE") };

  assert.match(editor(calc, { problems: { formula: "Campo origen: elige un campo." } }), /role="alert"[^>]*>Campo origen: elige un campo\./);
});

test("un campo ya creado o en guardado no se puede editar; un error del servidor se muestra", () => {
  const done = editor({ ...named(1, 1, "A"), status: "done" });

  assert.match(done, /Campo creado/);
  assert.match(done, /<input id="nombre-1"[^>]*disabled=""/);
  assert.match(done, /<select id="tipo-1"[^>]*disabled=""/);

  assert.match(editor({ ...named(1, 1, "A"), status: "error", error: "Ya existe un campo" }), /role="alert"[^>]*>Ya existe un campo/);
  assert.match(editor(named(1, 1, "A"), { disabled: true }), /<input id="etiqueta-1"[^>]*disabled=""/);
});

test("la configuracion avanzada es una seccion colapsable cerrada, sin logica nueva", () => {
  const markup = editor(emptyRow(1, 1));

  assert.match(markup, /<details[^>]*><summary[^>]*>\s*Configuración avanzada/);
  assert.match(markup, /\(próximamente\)/);
  assert.match(markup, /Todavía no hay nada que configurar/);
  assert.doesNotMatch(markup, /<details[^>]* open/);
  assert.doesNotMatch(markup, /histórico|identificador estable|predeterminado.*<input/i);
});

test("cambios del editor llegan al contenedor como cambios parciales del campo", () => {
  const changes = [];
  const tree = CatalogFieldEditor({ row: emptyRow(1, 1), position: 1, fields: FIELDS, calculatedEnabled: true, onChange: (c) => changes.push(c) });
  const inputs = collect(tree, (node) => node.type === "input" || node.type === "select");
  const byId = (id) => inputs.find((node) => node.props.id === id);

  byId("nombre-1").props.onChange({ target: { value: "NUM" } });
  byId("etiqueta-1").props.onChange({ target: { value: "Num" } });
  byId("tipo-1").props.onChange({ target: { value: "DATE" } });
  byId("obligatorio-1").props.onChange({ target: { checked: true } });

  assert.deepEqual(changes, [{ nombre_campo: "NUM" }, { etiqueta: "Num" }, { tipo: "DATE" }, { obligatorio: true }]);
});

// --- formulario ----------------------------------------------------------------------------------------------------------

test("el formulario conecta lista, editor, guardado y boton de carga sin temporizadores", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /<CatalogFieldList/);
  assert.match(form, /<CatalogFieldEditor/);
  assert.match(form, /<LoadingButton type="submit" loading=\{submitting\} loadingLabel="Guardando campos\.\.\."/);
  assert.match(form, /Crear campos/);
  assert.match(form, /await saveRows\(/);
  assert.doesNotMatch(form, /setTimeout|setInterval/);
  // Un segundo envio (Enter repetido, doble clic antes de pintar) no arranca otro guardado.
  assert.match(form, /if \(saving\.current\) \{\s*return;\s*\}/);
  assert.match(form, /saving\.current = true;[\s\S]*?finally \{\s*saving\.current = false;\s*setSubmitting\(false\);/);
  // Se valida todo antes de enviar nada.
  assert.ok(form.indexOf("firstInvalidRow(rows, fields)") < form.indexOf("await saveRows("));
  assert.match(form, /invalidIds=\{invalidIds\}/);
  assert.match(form, /noValidate/);
});

test("Cancelar y las acciones de la lista se deshabilitan mientras se guarda", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /disabled=\{submitting\}\s*\n\s*className=\{btnSecondary\}/);
  assert.match(form, /<CatalogFieldList[\s\S]*?disabled=\{submitting\}/);
  assert.match(form, /<CatalogFieldEditor[\s\S]*?disabled=\{submitting\}/);
});

test("dos columnas en pantallas anchas y apiladas (lista primero) en las angostas", () => {
  const form = source("components/NewCatalogFieldForm.tsx");
  const grid = form.match(/className="(grid[^"]*)"/)[1];

  assert.match(grid, /lg:grid-cols-\[minmax\(0,20rem\)_minmax\(0,1fr\)\]/);
  assert.doesNotMatch(grid.replace(/lg:grid-cols-\S+/, ""), /grid-cols/, "sin columnas por debajo de lg: se apilan");
  assert.ok(form.indexOf("<CatalogFieldList") < form.indexOf("<CatalogFieldEditor"));
});

test("la pagina de nuevo campo y sus permisos no cambian", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/new/page.tsx");

  assert.match(page, /<NewCatalogFieldForm/);
  assert.match(page, /FieldsAccessDenied/);
  assert.match(page, /nextOrden=\{nextOrden\}/);
  assert.match(page, /fields=\{schema\.fields\.filter\(\(field\) => field\.activo\)\}/);
});
