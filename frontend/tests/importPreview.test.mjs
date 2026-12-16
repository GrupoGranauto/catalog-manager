// Importador avanzado: configuracion de columnas, mapeo y piezas de la vista previa (`npm test`). Evidencia: UNIT TEST (logica, render estatico y codigo fuente).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

const { ColumnsEditor, SampleTable, ValidationSummary } = await loadTsx("@/components/ImportPreview");
const lib = await loadTsx("@/lib/importPreview");

const analyzed = (indice, nombre_campo, tipo = "STRING", duplicado = false) => ({ indice, nombre_campo, etiqueta_original: nombre_campo.toLowerCase(), tipo, duplicado, vacios: 0 });
const columns = lib.initColumns([analyzed(0, "NOMBRE"), analyzed(1, "EDAD", "INT64"), analyzed(2, "NOTA", "STRING", true)]);

test("se envian solo las columnas elegidas, en su orden y con el nombre normalizado", () => {
  const chosen = [{ ...columns[1], nombre: " anios " }, columns[0], { ...columns[2], incluir: false }];

  assert.deepEqual(lib.columnsPayload(chosen), [{ indice: 1, nombre_campo: "ANIOS", tipo: "INT64" }, { indice: 0, nombre_campo: "NOMBRE", tipo: "STRING" }]);
  assert.deepEqual(lib.columnSample(chosen, [["Ana", "30", "x"], [null, null, "solo descartada"]]), { headers: ["ANIOS", "NOMBRE"], rows: [["30", "Ana"]] });
});

test("nombres invalidos, repetidos o ninguna columna se detienen antes de enviar", () => {
  assert.equal(lib.columnsProblem(columns), null);
  assert.match(lib.columnsProblem(columns.map((c) => ({ ...c, incluir: false }))), /al menos una/);
  assert.match(lib.columnsProblem([columns[0], { ...columns[1], nombre: "nombre" }]), /marcados/);
  assert.match(lib.columnsProblem([{ ...columns[0], nombre: "REGISTRO_ID" }]), /marcados/);
  assert.equal(lib.columnsProblem([columns[0], { ...columns[1], nombre: "NOMBRE", incluir: false }]), null, "una columna descartada no cuenta");
});

test("mapeo: obligatorios, columnas repetidas y muestra por campo", () => {
  assert.match(lib.mappingProblem(["A"], { A: null, B: 0 }), /Asigna una columna a: A/);
  assert.match(lib.mappingProblem([], { A: 0, B: 0 }), /dos campos/);
  assert.match(lib.mappingProblem([], { A: null }), /al menos una/);
  assert.equal(lib.mappingProblem(["A"], { A: 1, B: null }), null);
  assert.deepEqual(lib.mappingSample(["A", "B", "C"], { A: 1, B: null, C: 0 }, [["x", "y"]]), { headers: ["A", "C"], rows: [["y", "x"]] });
});

test("solo se ofrece importar si hay algo que escribir o nada que corregir", () => {
  const base = { bloqueado: false, registros_a_insertar: 0, registros_a_actualizar: 0, duplicados_omitidos: 0, filas_omitidas: 0, duplicados: [], errores: [] };

  assert.equal(lib.canImport(base), true);
  assert.equal(lib.canImport({ ...base, registros_a_insertar: 2, filas_omitidas: 1 }), true);
  assert.equal(lib.canImport({ ...base, filas_omitidas: 1 }), false);
  assert.equal(lib.canImport({ ...base, bloqueado: true, registros_a_insertar: 2 }), false);
});

test("la vista previa muestra columnas, muestra y errores por fila", () => {
  const editor = renderToStaticMarkup(createElement(ColumnsEditor, { columns, disabled: false, onChange: () => {} }));

  assert.equal((editor.match(/type="checkbox"/g) ?? []).length, 3);
  assert.equal((editor.match(/<select\b/g) ?? []).length, 3);
  assert.match(editor, /Encabezado repetido/);
  assert.match(editor, /Mover nombre abajo/);

  assert.match(renderToStaticMarkup(createElement(SampleTable, { headers: ["NOMBRE"], rows: [["Ana"]] })), /Primeras 1 filas[\s\S]*Ana/);
  assert.match(
    renderToStaticMarkup(createElement(ValidationSummary, { validation: { bloqueado: true, errores: ["Fila 3: EDAD: no es un entero"], duplicados: [], filas_omitidas: 1 } })),
    /No se importará ninguna fila[\s\S]*Fila 3: EDAD/,
  );
});

test("ambas pantallas revisan antes de escribir y reinician la revision al cambiar algo", () => {
  const records = source("components/ImportRecordsForm.tsx");
  const creation = source("components/NewCatalogForm.tsx");

  assert.match(records, /if \(!review\) \{\s*await runReview\(file\);\s*return;\s*\}/);
  assert.match(records, /\/import-preview`/);
  assert.equal((records.match(/setReview\(null\)/g) ?? []).length >= 6, true);
  assert.match(creation, /if \(!review\) \{\s*setReview\(\(await previewFile\(file, columns\)\)\.validacion\);\s*return;\s*\}/);
  assert.match(creation, /function handleColumnsChange\(next: ImportColumn\[\]\) \{\s*setColumns\(next\);\s*setReview\(null\);/);
});
