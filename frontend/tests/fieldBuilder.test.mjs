// Fase 2, Pasos B y E: constructor de campos maestro-detalle (lista + editor) y guardado por lote (`npm test`).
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

const { addRow, canRemoveRow, dropRow, emptyRow, firstInvalidRow, moveRow, removeRow, rowProblems, rowSummary, updateRow, withKind } = builder;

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

test("agregar un campo lo crea vacio, al final de la lista, y lo deja seleccionado", () => {
  const first = { rows: [emptyRow(1)], selectedId: 1 };
  const second = addRow(first, 2);

  assert.equal(second.rows.length, 2);
  assert.equal(second.selectedId, 2);
  assert.equal(second.rows[1].kind, "normal");
  assert.equal(second.rows[1].nombre_campo, "");
  assert.equal(first.rows.length, 1, "no muta el estado anterior");
});

// --- orden AUTOMATICO: el orden es la posicion (1..n); nadie escribe numeros ----------------------------------------------

const orders = (rows) => rows.map((row) => row.orden);
const ids = (rows) => rows.map((row) => row.id);

test("orden automatico: el primer campo es 1 y cada nuevo campo toma la ultima posicion", () => {
  assert.equal(emptyRow(1).orden, 1);

  let state = { rows: [emptyRow(1)], selectedId: 1 };

  state = addRow(state, 2);
  state = addRow(state, 3);

  assert.deepEqual(orders(state.rows), [1, 2, 3]);
  assert.deepEqual(ids(state.rows), [1, 2, 3]);
});

test("quitar un borrador recalcula el orden sin huecos", () => {
  const state = { rows: builder.normalizeRowOrder([emptyRow(1), emptyRow(2), emptyRow(3), emptyRow(4)]), selectedId: 1 };

  assert.deepEqual(orders(removeRow(state, 2).rows), [1, 2, 3]);
  assert.deepEqual(ids(removeRow(state, 2).rows), [1, 3, 4]);
});

test("mover un campo recalcula el orden: posicion 1 = orden 1, posicion 2 = orden 2...", () => {
  const rows = builder.normalizeRowOrder([named(1, 1, "NOMBRE"), named(2, 2, "AGENCIA"), named(3, 3, "TELEFONO")]);
  const moved = dropRow(rows, 3, 2);                           // Telefono entre Nombre y Agencia

  assert.deepEqual(moved.map((row) => [row.nombre_campo, row.orden]), [["NOMBRE", 1], ["TELEFONO", 2], ["AGENCIA", 3]]);
  assert.deepEqual(orders(moveRow(rows, 1, 1)), [1, 2, 3], "subir y bajar tambien mantienen 1..n");
});

test("interaccion de referencia: Campo 4 a la posicion 2 deja 1, 4, 2, 3 con orden 1..4", () => {
  const rows = builder.normalizeRowOrder([1, 2, 3, 4].map((n) => named(n, n, `CAMPO_${n}`)));
  const moved = dropRow(rows, 4, 2);

  assert.deepEqual(moved.map((row) => row.nombre_campo), ["CAMPO_1", "CAMPO_4", "CAMPO_2", "CAMPO_3"]);
  assert.deepEqual(orders(moved), [1, 2, 3, 4]);
});

test("nunca hay huecos, duplicados ni orden 0 tras cualquier secuencia de cambios", () => {
  let state = { rows: [emptyRow(1)], selectedId: 1 };

  for (const step of [() => addRow(state, 2), () => addRow(state, 3), () => addRow(state, 4), () => ({ ...state, rows: dropRow(state.rows, 4, 1) }), () => removeRow(state, 3), () => ({ ...state, rows: moveRow(state.rows, 1, 1) })]) {
    state = step();

    assert.deepEqual(orders(state.rows), state.rows.map((_, index) => index + 1));
    assert.ok(orders(state.rows).every((value) => value >= 1));
  }
});

test("el lote respeta la posicion visual y no envia numeros de orden", async () => {
  const rows = builder.normalizeRowOrder([named(1, 1, "NOMBRE"), named(2, 2, "AGENCIA"), named(3, 3, "TELEFONO")]);
  const reordered = dropRow(rows, 3, 2);
  const calls = [];

  await submitBatch(reordered, FIELDS, async (payload) => { calls.push(payload); return okBody(reordered); });

  assert.deepEqual(calls[0].fields.map((item) => item.nombre_campo), ["NOMBRE", "TELEFONO", "AGENCIA"]);
  assert.ok(calls[0].fields.every((item) => !("orden" in item)), "el servidor asigna el orden segun la posicion en el arreglo");
});

test("mover campos no cambia las referencias de un calculado (siguen por client_id estable)", () => {
  const fecha = { ...named(1, 1, "FECHA_ALTA", "Alta"), tipo: "DATE" };
  const calc = { ...named(2, 2, "EDAD", "Edad"), kind: "calculated", draft: { ...emptyDraft("AGE"), source: "client:c1" } };
  const rows = builder.normalizeRowOrder([fecha, calc]);
  const moved = moveRow(rows, 1, 1);                           // la fecha pasa debajo del calculado

  assert.deepEqual(ids(moved), [2, 1]);
  assert.deepEqual(builder.buildBatchField(moved[0]).calculo.args, [{ field: { kind: "client", id: "c1" } }]);
  assert.equal(builder.buildBatchField(moved[1]).client_id, "c1", "el client_id no cambia al mover");
  assert.equal(rowProblems(moved[0], FIELDS, moved).formula, undefined, "la formula sigue siendo valida");
});

test("no existe un campo manual de orden en el constructor", () => {
  const markup = html(createElement(CatalogFieldEditor, { row: emptyRow(1), position: 1, fields: FIELDS, calculatedEnabled: true, onChange: () => {} }));

  assert.doesNotMatch(markup, /type="number"|id="orden|name="orden|>Orden</);
  assert.doesNotMatch(source("components/NewCatalogFieldForm.tsx"), /nextOrden|name="orden"/);
  assert.doesNotMatch(source("components/CatalogFieldEditor.tsx"), /orden/i);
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

// --- guardado por lote ---------------------------------------------------------------------------------------------------

const { buildBatchField, buildBatchPayload, submitBatch, referenceFields, draftFieldsOf, clientIdOf, viewNotice } = builder;

const okBody = (rows, view = { status: "not_required" }) => ({ ok: true, status: 201, json: async () => ({ status: "created", count: rows.length, fields: rows.map((row) => ({ client_id: clientIdOf(row), campo_id: `real-${row.id}` })), view }) });
const failBody = (detail, status = 400) => ({ ok: false, status, json: async () => ({ detail }) });
const issue = (code, client_id, field, message = code, extra = {}) => ({ code, message, client_id, field, ...extra });
const rejection = (issues, status = 400) => failBody({ ...issues[0], errors: issues }, status);

test("se envia UNA sola solicitud con todos los borradores, en el orden de la lista y con su client_id", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B", "b", { tipo: "INT64", obligatorio: true }), named(3, 3, "C")];
  const calls = [];

  const result = await submitBatch(rows, FIELDS, async (payload) => {
    calls.push(payload);

    return okBody(rows);
  });

  assert.equal(calls.length, 1, "un solo POST, no uno por campo");
  assert.deepEqual(
    calls[0].fields.map((item) => [item.client_id, item.nombre_campo]),
    [["c1", "A"], ["c2", "B"], ["c3", "C"]],
  );
  assert.equal(result.outcome, "created");
});

test("el client_id sale del id interno del borrador: estable y valido para el backend", () => {
  const row = named(7, 1, "A");

  assert.equal(clientIdOf(row), "c7");
  assert.equal(clientIdOf(row), clientIdOf({ ...row, nombre_campo: "OTRO", etiqueta: "x" }), "no cambia al editar");
  assert.match(clientIdOf(row), /^[A-Za-z0-9_-]{1,64}$/);
});

test("campo normal: tipo y obligatorio, sin orden (el servidor lo asigna en el orden del lote)", () => {
  const field = buildBatchField({ ...named(1, 9, " num_empleado ", "Num Empleado"), tipo: "INT64", obligatorio: true });

  assert.deepEqual(field, { client_id: "c1", nombre_campo: "NUM_EMPLEADO", etiqueta: "Num Empleado", tipo: "INT64", obligatorio: true });
  assert.equal("orden" in field, false);
});

test("campo calculado: sin tipo, nunca obligatorio y referencias TIPADAS (existente o del lote)", () => {
  const nacimiento = { ...named(1, 1, "FECHA_ALTA", "Alta"), tipo: "DATE" };
  const edadDelLote = { ...named(2, 2, "EDAD", "Edad"), kind: "calculated", obligatorio: true, tipo: "STRING", draft: { ...emptyDraft("AGE"), source: "client:c1" } };
  const edadExistente = { ...named(3, 3, "EDAD2", "Edad 2"), kind: "calculated", draft: { ...emptyDraft("AGE"), source: "nac" } };

  assert.deepEqual(buildBatchField(edadDelLote), {
    client_id: "c2", nombre_campo: "EDAD", etiqueta: "Edad", obligatorio: false, calculo: { v: 1, op: "AGE", args: [{ field: { kind: "client", id: "c1" } }] },
  });
  assert.deepEqual(buildBatchField(edadExistente).calculo.args, [{ field: { kind: "field", id: "nac" } }]);
  assert.equal("tipo" in buildBatchField(edadDelLote), false);
  assert.deepEqual(buildBatchPayload([nacimiento, edadDelLote]).fields.map((item) => item.client_id), ["c1", "c2"]);
});

test("las formulas con varios operandos y separadores conservan su forma y solo tipan los campos", () => {
  const concat = {
    ...named(5, 5, "NOMBRE_COMPLETO"), kind: "calculated",
    draft: { ...emptyDraft("CONCAT"), parts: [{ kind: "field", campoId: "client:c1" }, { kind: "sep", sep: " " }, { kind: "field", campoId: "nom" }] },
  };

  assert.deepEqual(buildBatchField(concat).calculo.args, [{ field: { kind: "client", id: "c1" } }, { sep: " " }, { field: { kind: "field", id: "nom" } }]);
});

test("un calculado puede usar los campos NORMALES del lote, pero no a si mismo ni a otro calculado", () => {
  const fecha = { ...named(1, 1, "FECHA_ALTA", "Alta"), tipo: "DATE" };
  const calc = { ...named(2, 2, "EDAD", "Edad"), kind: "calculated", draft: { ...emptyDraft("AGE"), source: "client:c1" } };
  const other = { ...named(3, 3, "OTRA", "Otra"), kind: "calculated", draft: { ...emptyDraft("AGE"), source: "client:c2" } };
  const rows = [fecha, calc, other];

  assert.deepEqual(draftFieldsOf(rows).map((item) => item.campo_id), ["client:c1"]);
  assert.deepEqual(draftFieldsOf(rows, 1).map((item) => item.campo_id), [], "no se ofrece a si mismo");
  assert.deepEqual(referenceFields(rows, FIELDS).map((item) => item.campo_id), ["nac", "nom", "client:c1"]);
  assert.equal(rowProblems(calc, FIELDS, rows).formula, undefined, "origen = campo del lote: valido");
  assert.match(rowProblems(other, FIELDS, rows).formula, /Campo origen/, "un calculado no es origen de otro");
  assert.equal(firstInvalidRow([fecha, calc], FIELDS), null);
});

test("quitar el borrador que usa un calculado deja la formula con un problema, sin enviar nada", async () => {
  const calc = { ...named(2, 2, "EDAD", "Edad"), kind: "calculated", draft: { ...emptyDraft("AGE"), source: "client:c1" } };
  let calls = 0;

  const result = await submitBatch([calc], FIELDS, async () => (calls += 1) && okBody([calc]));

  assert.equal(result.outcome, "invalid");
  assert.equal(calls, 0);
});

test("exito: cada borrador queda creado con el campo_id del servidor (client_id -> campo_id)", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B")];
  const result = await submitBatch(rows, FIELDS, async () => okBody(rows));

  assert.equal(result.outcome, "created");
  assert.deepEqual(result.rows.map((row) => [row.status, row.campoId]), [["done", "real-1"], ["done", "real-2"]]);
  assert.deepEqual(result.view, { status: "not_required" });
  assert.equal(viewNotice(result.view), null);
});

test("view.status = pending se informa: no es un exito completo y no navega solo", async () => {
  const rows = [named(1, 1, "A")];
  const pending = await submitBatch(rows, FIELDS, async () => okBody(rows, { status: "pending", reason: "sync_failed" }));

  assert.equal(pending.view.status, "pending");
  assert.equal(viewNotice(pending.view).tone, "warning");
  assert.match(viewNotice(pending.view).text, /Actualizar tabla/);
  assert.equal(viewNotice({ status: "pending", reason: "table_missing" }).tone, "info");
  assert.equal(viewNotice({ status: "ready" }), null);
});

test("errores por campo: el codigo estable decide el control y el client_id decide el borrador; ninguno se creo", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B"), named(3, 3, "C")];
  const result = await submitBatch(rows, FIELDS, async () =>
    rejection([
      issue("FIELD_NAME_DUPLICATE", "c2", "nombre_campo", "Ya existe un campo con el nombre 'B' en este catalogo", { status: 409 }),
      issue("FIELD_LABEL_INVALID", "c2", "etiqueta", "La etiqueta es obligatoria."),
      issue("FIELD_TYPE_UNSUPPORTED", "c3", "tipo", "Tipo no soportado: RARO"),
    ]),
  );

  assert.equal(result.outcome, "failed");
  assert.equal(result.failure.kind, "issues");
  assert.deepEqual(result.rows.map((row) => row.status), ["idle", "error", "error"], "el sin errores vuelve a idle: el lote es atomico");
  assert.deepEqual(result.rows[1].issues, { nombre: "Ya existe un campo con el nombre 'B' en este catalogo", etiqueta: "La etiqueta es obligatoria." });
  assert.equal(result.rows[1].errorField, "nombre", "el primero");
  assert.equal(result.rows[2].errorField, "tipo");
  assert.equal(result.firstErrorId, 2);
  assert.equal(result.firstErrorControl, "nombre");
});

test("los errores de formula y de referencia van al control de la formula", async () => {
  const rows = [{ ...named(1, 1, "EDAD", "Edad"), kind: "calculated", draft: { ...emptyDraft("AGE"), source: "nac" } }];
  const result = await submitBatch(rows, FIELDS, async () => rejection([issue("FIELD_REFERENCE_INVALID", "c1", "calculo", "La referencia apunta a un client_id que no esta en el lote.")]));

  assert.equal(result.rows[0].errorField, "formula");
  assert.match(result.rows[0].issues.formula, /client_id/);
});

test("un problema sin borrador asociado se muestra como general, sin perder el detalle", async () => {
  const rows = [named(1, 1, "A")];
  const result = await submitBatch(rows, FIELDS, async () =>
    rejection([issue("FIELD_CALCULATION_LIMIT", undefined, "calculo", "Un catalogo admite como maximo 20 campos calculados."), issue("FIELD_ORDER_INVALID", "c1", "orden", "Ya existe un campo con ese orden.")], 409),
  );

  assert.deepEqual(result.general, ["Un catalogo admite como maximo 20 campos calculados."]);
  assert.equal(result.rows[0].issues.general, "Ya existe un campo con ese orden.");
  assert.equal(result.rows[0].errorField, undefined);
});

test("FIELD_STRUCTURE_CONFLICT: se informa, los borradores se conservan, NO se reintenta ni se vuelve a POST individuales", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B")];
  let calls = 0;

  const result = await submitBatch(rows, FIELDS, async () => {
    calls += 1;

    return failBody({ code: "FIELD_STRUCTURE_CONFLICT", message: "La estructura esta siendo modificada.", errors: [{ code: "FIELD_STRUCTURE_CONFLICT", message: "La estructura esta siendo modificada." }] }, 409);
  });

  assert.equal(calls, 1, "ni retry automatico ni fallback secuencial");
  assert.equal(result.outcome, "failed");
  assert.equal(result.failure.kind, "structure-conflict");
  assert.deepEqual(result.rows.map((row) => [row.status, row.nombre_campo]), [["idle", "A"], ["idle", "B"]], "borradores intactos y de nuevo editables");
});

test("FIELD_ORDER_CONFLICT se distingue del conflicto estructural", async () => {
  const rows = [named(1, 1, "A")];
  const result = await submitBatch(rows, FIELDS, async () => failBody({ code: "FIELD_ORDER_CONFLICT", message: "El orden cambio." }, 409));

  assert.equal(result.failure.kind, "order-conflict");
  assert.equal(result.rows[0].status, "idle");
});

test("fila de control ausente, permisos y errores sin detalle se muestran tal cual", async () => {
  const rows = [named(1, 1, "A")];
  const missing = await submitBatch(rows, FIELDS, async () => failBody({ code: "FIELD_STRUCTURE_CONTROL_MISSING", message: "Sin control." }, 500));

  assert.equal(missing.failure.kind, "control-missing");
  assert.equal(missing.failure.message, "Sin control.");

  const text = await submitBatch(rows, FIELDS, async () => failBody("No tienes permiso", 403));

  assert.deepEqual(text.failure, { kind: "global", message: "No tienes permiso", status: 403 });

  const empty = await submitBatch(rows, FIELDS, async () => ({ ok: false, status: 500, json: async () => ({}) }));

  assert.equal(empty.failure.message, "No se pudo completar la operación");
  assert.equal(empty.rows[0].status, "idle");
});

test("un fallo de red o una excepcion rara muestran un mensaje y liberan los borradores", async () => {
  const rows = [named(1, 1, "A")];
  const network = await submitBatch(rows, FIELDS, async () => { throw new Error("Failed to fetch"); });

  assert.deepEqual(network.failure, { kind: "global", message: "Failed to fetch" });
  assert.equal(network.rows[0].status, "idle");

  const weird = await submitBatch(rows, FIELDS, async () => { throw "x"; });

  assert.equal(weird.failure.message, builder.MSG_UNEXPECTED);
});

test("si todo esta creado no hay nada que guardar", async () => {
  let calls = 0;
  const result = await submitBatch([{ ...named(1, 1, "A"), status: "done" }], FIELDS, async () => (calls += 1) && okBody([]));

  assert.deepEqual(result, { outcome: "nothing-to-save" });
  assert.equal(calls, 0);
});

test("una formula incompleta o un nombre invalido nunca llegan al servidor", async () => {
  let calls = 0;
  const incomplete = [{ ...named(1, 1, "EDAD", "Edad"), kind: "calculated", draft: emptyDraft("AGE") }];
  const invalid = [named(1, 1, "APV ID", "x")];

  for (const rows of [incomplete, invalid]) {
    const result = await submitBatch(rows, FIELDS, async () => (calls += 1) && okBody(rows));

    assert.equal(result.outcome, "invalid");
    assert.equal(result.firstInvalidId, 1);
  }

  assert.equal(calls, 0);
});

// --- orden de la lista ---------------------------------------------------------------------------------------------------

test("subir, bajar y soltar reordenan solo el estado local; el orden del lote sigue a la lista", async () => {
  const rows = [named(1, 1, "A"), named(2, 2, "B"), named(3, 3, "C")];

  assert.deepEqual(moveRow(rows, 3, -1).map((row) => row.id), [1, 3, 2]);
  assert.deepEqual(moveRow(rows, 1, -1).map((row) => row.id), [1, 2, 3], "en el borde no hace nada");
  assert.deepEqual(moveRow(rows, 3, 1).map((row) => row.id), [1, 2, 3]);
  assert.deepEqual(dropRow(rows, 3, 1).map((row) => row.id), [3, 1, 2]);
  assert.deepEqual(dropRow(rows, 1, 3).map((row) => row.id), [2, 3, 1]);

  const calls = [];

  await submitBatch(moveRow(rows, 3, -1), FIELDS, async (payload) => { calls.push(payload); return okBody(rows); });

  assert.deepEqual(calls[0].fields.map((item) => item.nombre_campo), ["A", "C", "B"], "se crean en el orden mostrado");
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

test("solo el campo seleccionado esta marcado como actual y, sin reordenamiento, no hay asa ni botones de orden", () => {
  const markup = html(list());

  assert.equal(count(markup, 'aria-current="true"'), 1);
  assert.match(markup, /<li[^>]*class="flex items-stretch bg-primary-soft[^"]*"[^>]*><button[^>]*aria-current="true"/);
  assert.equal(count(markup, "lucide-grip-vertical"), 0);
  assert.doesNotMatch(markup, /draggable|Mover /);
});

function reorderProps(extra = {}) {
  return { reorder: { dragId: null, overId: null, move: () => {}, dragProps: (id) => ({ draggable: true, "data-drag": id }), ...extra } };
}

test("con reordenamiento: asa de arrastre, posicion y botones de subir y bajar accesibles por campo", () => {
  const markup = html(list(reorderProps()));

  assert.equal(count(markup, "lucide-grip-vertical"), 3);
  assert.equal(count(markup, 'draggable="true"'), 3);
  assert.match(markup, /Se crean en este orden\. Arrastra un campo o usa las flechas para cambiarlo\./);
  assert.match(markup, /<button[^>]*disabled=""[^>]*aria-label="Mover Num Empleado arriba"/, "el primero no sube");
  assert.match(markup, /aria-label="Mover Num Empleado abajo"/);
  assert.match(markup, /<button[^>]*disabled=""[^>]*aria-label="Mover Edad abajo"/, "el ultimo no baja");
  assert.equal(count(markup, "data-move-id="), 6, "dos botones por campo");
  assert.match(markup, />1\.<\/span>Num Empleado</);
});

test("los botones de orden avisan al contenedor con el id y la direccion; no hay solicitud por movimiento", () => {
  const moves = [];
  const tree = list(reorderProps({ move: (id, direction) => moves.push([id, direction]) }));
  const groups = collect(tree, (node) => node.props && typeof node.props.onMove === "function" && node.props.label !== undefined);

  assert.equal(groups.length, 3, "un par de botones por campo");
  assert.deepEqual(groups.map((node) => node.props.label), ["Num Empleado", "Fecha Nacimiento", "Edad"]);
  groups[1].props.onMove(2, -1);
  groups[1].props.onMove(2, 1);
  assert.deepEqual(moves, [[2, -1], [2, 1]]);
});

test("mientras se guarda o con un campo ya creado, el orden no se puede cambiar", () => {
  const saving = html(list({ ...reorderProps(), disabled: true }));
  const moveButtons = saving.match(/<button[^>]*data-move-id[^>]*>/g) ?? [];

  assert.equal(moveButtons.length, 6);
  assert.ok(moveButtons.every((button) => /\sdisabled=""/.test(button)));

  const done = html(list({ ...reorderProps(), rows: [{ ...listRows[0], status: "done" }, listRows[1]] }));

  assert.ok((done.match(/<button[^>]*data-move-id[^>]*>/g) ?? []).every((button) => /\sdisabled=""/.test(button)));
});

test("el arrastre resalta el campo origen y el destino", () => {
  const markup = html(list(reorderProps({ dragId: 1, overId: 3 })));

  assert.match(markup, /<li[^>]*data-row-id="1"[^>]*class="[^"]*opacity-50/);
  assert.match(markup, /<li[^>]*data-row-id="3"[^>]*class="[^"]*shadow-\[inset_0_-2px_0_0_var\(--color-primary\)\]/, "se arrastra hacia abajo: la linea de destino va debajo");

  const upward = html(list(reorderProps({ dragId: 3, overId: 1 })));

  assert.match(upward, /<li[^>]*data-row-id="1"[^>]*class="[^"]*shadow-\[inset_0_2px_0_0_var\(--color-primary\)\]/, "se arrastra hacia arriba: la linea va encima");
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
  assert.match(markup, /<button[^>]*id="obligatorio-1"[^>]*role="switch"[^>]*aria-checked="false"[^>]*disabled=""/);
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

  assert.match(editor({ ...named(1, 1, "A"), status: "error", error: "Ya existe un campo" }), /role="alert"[\s\S]*?Ya existe un campo/);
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
  const required = collect(tree, (node) => node.props && typeof node.props.onObligatorioChange === "function")[0];

  required.props.onObligatorioChange(true);

  assert.deepEqual(changes, [{ nombre_campo: "NUM" }, { etiqueta: "Num" }, { tipo: "DATE" }, { obligatorio: true }]);
});

// --- formulario ----------------------------------------------------------------------------------------------------------

test("el formulario guarda por LOTE: una solicitud al endpoint batch, sin POST secuenciales ni fallback, y con boton de carga sin temporizadores", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /<CatalogFieldList/);
  assert.match(form, /<CatalogFieldEditor/);
  assert.match(form, /<LoadingButton type="submit" icon=\{<Plus className="h-4 w-4" aria-hidden="true" \/>\} loading=\{submitting\} loadingLabel="Creando campos\.\.\."/);
  assert.match(form, /<LoadingOverlay active=\{submitting\} label="Creando campos\.\.\."/);
  assert.match(form, /Crear campos/);
  assert.match(form, /await submitBatch\(/);
  assert.match(form, /`\$\{API_URL\}\/catalogs\/\$\{catalogId\}\/fields\/batch`/);
  assert.doesNotMatch(form, /\/fields`,\s*\{/, "ya no se publica en el endpoint individual");
  assert.doesNotMatch(form, /saveRows|buildPayload/);
  assert.doesNotMatch(form, /setTimeout|setInterval/);
  // Un segundo envio (Enter repetido, doble clic antes de pintar) no arranca otro guardado.
  assert.match(form, /if \(saving\.current \|\| createdNotice\) \{\s*return;\s*\}/);
  assert.match(form, /saving\.current = true;[\s\S]*?finally \{[^}]*if \(!completed\) \{\s*saving\.current = false;\s*setSubmitting\(false\);/);
  // Se valida todo antes de enviar nada.
  assert.ok(form.indexOf("firstInvalidRow(rows, fields)") < form.indexOf("await submitBatch("));
  assert.match(form, /invalidIds=\{invalidIds\}/);
  assert.match(form, /noValidate/);
});

test("los conflictos recargan la estructura, conservan los borradores y nunca reintentan solos", () => {
  const form = source("components/NewCatalogFieldForm.tsx");
  const conflict = form.match(/if \(failure\.kind === "structure-conflict"[\s\S]*?return;\s*\}/)[0];

  assert.match(conflict, /router\.refresh\(\)/);
  assert.match(conflict, /setNotice\(/);
  assert.doesNotMatch(conflict, /submitBatch|handleSubmit|setRows\(\[/);
  assert.equal(count(form, "await submitBatch("), 1, "un solo envio por accion del usuario");
  assert.match(form, /no se creó ningún campo/);
});

test("si la vista de calculados queda pendiente no se navega solo y se avisa", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /const pending = viewNotice\(result\.view\);\s*if \(pending\) \{\s*setCreatedNotice\(pending\);\s*return;\s*\}\s*completed = true;\s*unsaved\.leave\(\(\) => \{\s*router\.push\(fieldsPath\);/);
  assert.match(form, /Campos creados correctamente\./);
  assert.match(form, /Ir a los campos/);
});

test("la lista del constructor recibe el reordenamiento local (sin solicitudes por movimiento)", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /useListReorder<number>\(/);
  assert.match(form, /reorder=\{reorder\}/);
  assert.match(form, /setRows\(\(current\) => moveRow\(current, id, direction\)\)/);
  assert.match(form, /setRows\(\(current\) => dropRow\(current, fromId, toId\)\)/);
});

test("Cancelar y las acciones de la lista se deshabilitan mientras se guarda", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /disabled=\{submitting\}\s*\n\s*className=\{btnSecondary\}/);
  assert.match(form, /<CatalogFieldList[\s\S]*?disabled=\{locked\}/);
  assert.match(form, /<CatalogFieldEditor[\s\S]*?disabled=\{locked\}/);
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
  assert.doesNotMatch(page, /nextOrden/, "el orden ya no se calcula ni se pide: depende de la posicion");
  assert.match(page, /fields=\{schema\.fields\.filter\(\(field\) => field\.activo\)\}/);
});
