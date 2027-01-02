// Campos calculados (V1) en el frontend: contrato con el backend, formulario, registros, importacion y exportacion (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  CALCULATED_OPERATIONS,
  CONCAT_SEPARATORS,
  MAX_CONCAT_PARTS,
  MIN_CONCAT_PARTS,
  MSG_CALCULATED_CONVERSION,
  MSG_EXPORT_NOT_IMPORTABLE,
  MSG_IMPORT_CALCULATED_NOTE,
  allowedTypesFor,
  buildFormula,
  calculatedFieldsEnabled,
  calculatedFieldsOf,
  capturableFields,
  draftFromFormula,
  eligibleFields,
  emptyDraft,
  formulaSummary,
  importableFields,
  isCalculatedField,
  isZeroNumber,
  resultTypeOf,
  transitionDraft,
  validateDraft,
} from "../src/lib/calculatedFields.ts";
import { MSG_PENDING_UPDATE, MSG_PENDING_VIEW, parseTableSyncStatus, pendingMessage } from "../src/lib/tableSync.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));
const backend = (path) => read(new URL(`../../backend/app/${path}`, import.meta.url));

const field = (campo_id, tipo, extra = {}) => ({ campo_id, nombre_campo: campo_id.toUpperCase(), etiqueta: campo_id, tipo, activo: true, ...extra });

const FIELDS = [
  field("nac", "DATE"),
  field("ref", "DATETIME"),
  field("ts", "TIMESTAMP"),
  field("nombre", "STRING"),
  field("cant", "INT64"),
  field("prec", "NUMERIC"),
  field("foto", "IMAGEN"),
  field("flag", "BOOL"),
  field("viejo", "DATE", { activo: false }),
  field("edad", "INT64", { calculado: true }),
];

const draft = (op, patch = {}) => ({ ...emptyDraft(op), ...patch });
const parts = (...items) => items.map((item) => (typeof item === "string" ? { kind: "field", campoId: item } : { kind: "sep", sep: item.sep }));

// --- contrato con el backend -----------------------------------------------------------------------------------------

test("las operaciones, separadores y limites son los del motor del backend", () => {
  const engine = backend("services/calculated_fields.py");
  const operations = [...engine.match(/OPERATIONS = \(([^)]*)\)/)[1].matchAll(/OP_[A-Z_]+/g)].map((m) => engine.match(new RegExp(`${m[0]} = "([A-Z_]+)"`))[1]);
  const separators = Object.keys(JSON.parse(`{${engine.match(/SEPARATOR_SQL = \{(.*)\}/)[1].replace(/"([^"]*)": "[^"]*"/g, '"$1": 0')}}`));

  // LOOKUP no se ofrece en el editor de formulas: se define en «Referencia».
  assert.deepEqual([...CALCULATED_OPERATIONS], operations.filter((op) => op !== "LOOKUP"));
  assert.deepEqual([...CONCAT_SEPARATORS].sort(), separators.sort());
  assert.equal(MAX_CONCAT_PARTS, Number(engine.match(/MAX_CONCAT_PARTS = (\d+)/)[1]));
  assert.equal(MIN_CONCAT_PARTS, Number(engine.match(/MIN_CONCAT_PARTS = (\d+)/)[1]));
  assert.equal(CALCULATED_OPERATIONS.length, 8);
});

test("los tipos de operando aceptados son los del backend", () => {
  const engine = backend("services/calculated_fields.py");
  const types = (name) => [...engine.match(new RegExp(`${name} = frozenset\\(\\{([^}]*)\\}\\)`))[1].matchAll(/"([A-Z0-9]+)"/g)].map((m) => m[1]).sort();

  assert.deepEqual([...allowedTypesFor("AGE")].sort(), types("DATE_LIKE_TYPES"));
  assert.deepEqual([...allowedTypesFor("DATE_DIFF")].sort(), types("DATE_LIKE_TYPES"));
  assert.deepEqual([...allowedTypesFor("CONCAT")].sort(), types("CONCAT_TYPES"));
  assert.deepEqual([...allowedTypesFor("MULTIPLY")].sort(), types("NUMBER_TYPES"));
});

test("la visibilidad por rol del backend: VIEWER y EDITOR ven `calculado` sin formula; ADMIN y SUPER_ADMIN ven la formula", () => {
  const visibility = backend("services/visibility.py");
  const tuple = (name) => [...visibility.match(new RegExp(`${name} = (?:[A-Z_]+ \\+ )?\\(([^)]*)\\)`))[1].matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);

  assert.ok(tuple("FIELD_VIEWER").includes("calculado"));
  assert.ok(!tuple("FIELD_VIEWER").includes("calculo"));
  assert.ok(!tuple("FIELD_EDITOR").includes("calculo"));
  assert.ok(tuple("FIELD_FULL").includes("calculo"));
});

test("el tipo CatalogField modela calculado y calculo como opcionales (sin any)", () => {
  const schema = source("services/catalogSchema.ts");

  assert.match(schema, /calculado\?: boolean;/);
  assert.match(schema, /calculo\?: CalculatedFormula \| null;/);

  for (const path of ["lib/calculatedFields.ts", "components/CalculatedFormulaEditor.tsx", "components/ui/CalculatedBadge.tsx"]) {
    assert.doesNotMatch(source(path), /:\s*any\b|<any>|as any\b|Record<string, any>/, path);
  }
});

// --- bandera de interfaz ---------------------------------------------------------------------------------------------

test("la bandera de interfaz esta apagada por defecto y solo se enciende con 'true'", () => {
  const saved = process.env.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED;

  try {
    delete process.env.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED;
    assert.equal(calculatedFieldsEnabled(), false);

    for (const value of ["", "false", "0", "TRUE", "yes", "1"]) {
      process.env.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED = value;
      assert.equal(calculatedFieldsEnabled(), false, value);
    }

    process.env.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED = "true";
    assert.equal(calculatedFieldsEnabled(), true);
  } finally {
    if (saved === undefined) delete process.env.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED;
    else process.env.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED = saved;
  }
});

test("la bandera usa el nombre literal (Next lo incrusta) y esta documentada apagada en .env.example", () => {
  assert.match(source("lib/calculatedFields.ts"), /process\.env\.NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED === "true"/);

  const example = read(new URL("../.env.example", import.meta.url));

  assert.match(example, /^# NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED=false$/m);
  assert.doesNotMatch(example, /^NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED=true/m);
});

test("la interfaz de creacion depende de la bandera y los campos normales no", async () => {
  const form = source("components/NewCatalogFieldForm.tsx");
  const editor = source("components/CatalogFieldEditor.tsx");

  // Paso B: la eleccion Normal/Calculado vive en el editor del campo (SegmentedControl) y sigue detras de la bandera.
  assert.match(form, /const calculatedEnabled = calculatedFieldsEnabled\(\);/);
  assert.match(form, /calculatedEnabled=\{calculatedEnabled\}/);
  assert.match(editor, /\{calculatedEnabled && \(\s*<div className="space-y-2">[\s\S]*?<SegmentedControl/);
  // Paso E: un campo normal viaja en el lote con las mismas claves de siempre mas su client_id (y sin `orden`: el servidor lo asigna en el orden de la lista).
  const { buildBatchField, emptyRow } = await loadTsx("@/lib/fieldBuilder");
  const row = { ...emptyRow(1, 7), nombre_campo: " num_empleado ", etiqueta: "Num Empleado", tipo: "INT64", obligatorio: true };

  assert.deepEqual(buildBatchField(row), { client_id: "c1", nombre_campo: "NUM_EMPLEADO", etiqueta: "Num Empleado", tipo: "INT64", obligatorio: true });
  assert.equal(emptyRow(1, 1).kind, "normal");
});

// --- operandos elegibles ----------------------------------------------------------------------------------------------

test("solo se ofrecen como operando campos normales, activos y de tipo compatible", () => {
  const ids = (op) => eligibleFields(op, FIELDS).map((f) => f.campo_id);

  assert.deepEqual(ids("AGE"), ["nac", "ref", "ts"]);
  assert.deepEqual(ids("DATE_DIFF"), ["nac", "ref", "ts"]);
  assert.deepEqual(ids("CONCAT"), ["nombre", "cant", "prec"]);
  assert.deepEqual(ids("ADD"), ["cant", "prec"]);
  assert.deepEqual(ids("DIVIDE"), ["cant", "prec"]);

  for (const op of CALCULATED_OPERATIONS) {
    assert.ok(!ids(op).includes("edad"), `${op}: un calculado no es operando`);
    assert.ok(!ids(op).includes("foto") && !ids(op).includes("flag") && !ids(op).includes("viejo"), op);
  }
});

// --- AGE / DATE_DIFF --------------------------------------------------------------------------------------------------

test("AGE: campo origen obligatorio y compatible; la referencia es hoy por defecto", () => {
  assert.deepEqual(validateDraft(draft("AGE"), FIELDS), ["Campo origen: elige un campo."]);
  assert.deepEqual(validateDraft(draft("AGE", { source: "nac" }), FIELDS), []);
  assert.match(validateDraft(draft("AGE", { source: "nombre" }), FIELDS)[0], /no es válido/);
  assert.match(validateDraft(draft("AGE", { source: "nac", reference: "nac" }), FIELDS).join(" "), /dos campos distintos/);
  assert.deepEqual(validateDraft(draft("AGE", { source: "nac", reference: "ref" }), FIELDS), []);
  assert.equal(emptyDraft().reference, "");
});

test("AGE: la formula enviada no fija la zona horaria (la define el backend)", () => {
  assert.deepEqual(buildFormula(draft("AGE", { source: "nac" })), { v: 1, op: "AGE", args: [{ field: "nac" }] });
  assert.deepEqual(buildFormula(draft("AGE", { source: "nac", reference: "ref" })), { v: 1, op: "AGE", args: [{ field: "nac" }, { field: "ref" }] });
  assert.doesNotMatch(source("lib/calculatedFields.ts"), /Hermosillo/);
  assert.doesNotMatch(source("components/CalculatedFormulaEditor.tsx"), /Hermosillo|Zona horaria|zona horaria/i);   // la interfaz no expone ni fija la zona
});

test("al editar se conserva la zona de una formula existente", () => {
  const formula = { v: 1, op: "AGE", args: [{ field: "nac" }], timezone: "America/Tijuana" };

  assert.deepEqual(buildFormula(draftFromFormula(formula)), formula);
});

test("DATE_DIFF: solo dias, inicial obligatoria y final opcional (hoy)", () => {
  assert.deepEqual(validateDraft(draft("DATE_DIFF", { source: "nac" }), FIELDS), []);
  assert.deepEqual(buildFormula(draft("DATE_DIFF", { source: "nac" })), { v: 1, op: "DATE_DIFF", args: [{ field: "nac" }] });
  assert.deepEqual(buildFormula(draft("DATE_DIFF", { source: "nac", reference: "ts" })), { v: 1, op: "DATE_DIFF", args: [{ field: "nac" }, { field: "ts" }] });
  assert.match(validateDraft(draft("DATE_DIFF"), FIELDS)[0], /Fecha inicial/);

  const editor = source("components/CalculatedFormulaEditor.tsx");

  assert.match(editor, /<option value="DAY">Días<\/option>/);
  assert.doesNotMatch(editor, /value="(MONTH|YEAR|HOUR)"/);          // la unidad de «Días entre fechas» sigue siendo solo DAY
});

// --- CONCAT -------------------------------------------------------------------------------------------------------------

test("CONCAT: entre 2 y 5 partes, al menos dos campos y separadores solo de la lista", () => {
  const ok = draft("CONCAT", { parts: parts("nombre", { sep: " " }, "cant") });

  assert.deepEqual(validateDraft(ok, FIELDS), []);
  assert.match(validateDraft(draft("CONCAT", { parts: parts("nombre") }), FIELDS).join(" "), /entre 2 y 5/);
  assert.match(validateDraft(draft("CONCAT", { parts: parts("nombre", { sep: "-" }) }), FIELDS).join(" "), /al menos dos campos/);
  assert.match(validateDraft(draft("CONCAT", { parts: parts("nombre", { sep: " " }, "cant", { sep: "-" }, "prec", { sep: "/" }) }), FIELDS).join(" "), /entre 2 y 5/);
  assert.deepEqual(validateDraft(draft("CONCAT", { parts: parts("nombre", { sep: " " }, "cant", { sep: "-" }, "prec") }), FIELDS), []);
  assert.match(validateDraft(draft("CONCAT", { parts: parts("nombre", "") }), FIELDS).join(" "), /elige un campo/);
  assert.deepEqual([...CONCAT_SEPARATORS], [" ", "-", "/", ", ", ""]);
});

test("CONCAT: el separador es un select de la lista, nunca texto libre", () => {
  const editor = source("components/CalculatedFormulaEditor.tsx");
  const separator = editor.slice(editor.indexOf("Separador de la parte"), editor.indexOf("Separador de la parte") + 600);

  assert.match(separator, /CONCAT_SEPARATORS\.map/);
  assert.doesNotMatch(editor, /type="text"[^>]*sep|onChange=\{[^}]*sep: event\.target\.value\s*\}/);
});

test("CONCAT: tratar NULL como vacio es falso por defecto y viaja en la formula", () => {
  assert.equal(emptyDraft("CONCAT").nullAsEmpty, false);

  const formula = buildFormula(draft("CONCAT", { parts: parts("nombre", { sep: " " }, "cant"), nullAsEmpty: true }));

  assert.deepEqual(formula, { v: 1, op: "CONCAT", args: [{ field: "nombre" }, { sep: " " }, { field: "cant" }], null_as_empty: true });
  assert.equal(buildFormula(draft("CONCAT", { parts: parts("nombre", { sep: " " }, "cant") })).null_as_empty, false);
});

// --- aritmetica -----------------------------------------------------------------------------------------------------------

test("aritmetica: dos operandos, al menos un campo, numeros validos y divisor distinto de cero", () => {
  const field_ = (campoId) => ({ kind: "field", campoId });
  const number = (text) => ({ kind: "number", text });

  assert.deepEqual(validateDraft(draft("MULTIPLY", { left: field_("prec"), right: field_("cant") }), FIELDS), []);
  assert.deepEqual(validateDraft(draft("ADD", { left: field_("cant"), right: number("1.16") }), FIELDS), []);
  assert.match(validateDraft(draft("ADD", { left: number("1"), right: number("2") }), FIELDS).join(" "), /al menos un campo/);
  assert.match(validateDraft(draft("ADD", { left: field_("cant"), right: number("uno") }), FIELDS).join(" "), /número válido/);
  assert.match(validateDraft(draft("ADD", { left: field_("cant"), right: number("1e3") }), FIELDS).join(" "), /número válido/);
  assert.match(validateDraft(draft("DIVIDE", { left: field_("prec"), right: number("0") }), FIELDS).join(" "), /cero/);
  assert.match(validateDraft(draft("DIVIDE", { left: field_("prec"), right: number("0.0") }), FIELDS).join(" "), /cero/);
  assert.deepEqual(validateDraft(draft("DIVIDE", { left: number("10"), right: field_("cant") }), FIELDS), []);
  assert.deepEqual(validateDraft(draft("DIVIDE", { left: field_("prec"), right: number("4") }), FIELDS), []);
  assert.equal(isZeroNumber("0"), true);
  assert.equal(isZeroNumber("-0.00"), true);
  assert.equal(isZeroNumber("0.5"), false);
  assert.equal(isZeroNumber("abc"), false);
  assert.match(validateDraft(draft("ADD", { left: field_("nombre"), right: number("1") }), FIELDS).join(" "), /no es válido/);
});

test("aritmetica: la formula enviada usa operandos de campo o numero (texto)", () => {
  assert.deepEqual(
    buildFormula(draft("MULTIPLY", { left: { kind: "field", campoId: "prec" }, right: { kind: "number", text: " 1.16 " } })),
    { v: 1, op: "MULTIPLY", args: [{ field: "prec" }, { number: "1.16" }] },
  );
});

// --- tipo resultante (solo lectura) -----------------------------------------------------------------------------------

test("el tipo resultante se infiere para mostrarlo y el usuario no lo elige", () => {
  const f = (campoId) => ({ kind: "field", campoId });
  const n = (text) => ({ kind: "number", text });

  assert.equal(resultTypeOf(draft("AGE"), FIELDS), "INT64");
  assert.equal(resultTypeOf(draft("YEARS_MONTHS"), FIELDS), "STRING");
  assert.deepEqual(buildFormula(draft("YEARS_MONTHS", { source: "nac" })), { v: 1, op: "YEARS_MONTHS", args: [{ field: "nac" }] });
  assert.deepEqual(validateDraft(draft("YEARS_MONTHS", { source: "nac" }), FIELDS), []);
  assert.equal(resultTypeOf(draft("DATE_DIFF"), FIELDS), "INT64");
  assert.equal(resultTypeOf(draft("CONCAT"), FIELDS), "STRING");
  assert.equal(resultTypeOf(draft("DIVIDE"), FIELDS), "NUMERIC");
  assert.equal(resultTypeOf(draft("ADD", { left: f("cant"), right: f("cant") }), FIELDS), "INT64");
  assert.equal(resultTypeOf(draft("ADD", { left: f("cant"), right: n("5") }), FIELDS), "INT64");
  assert.equal(resultTypeOf(draft("ADD", { left: f("cant"), right: n("2.0") }), FIELDS), "INT64");
  assert.equal(resultTypeOf(draft("MULTIPLY", { left: f("prec"), right: f("cant") }), FIELDS), "NUMERIC");
  assert.equal(resultTypeOf(draft("MULTIPLY", { left: f("cant"), right: n("1.16") }), FIELDS), "NUMERIC");
  assert.equal(resultTypeOf(draft("SUBTRACT", { left: f(""), right: n("1") }), FIELDS), null);

  const editor = source("components/CalculatedFormulaEditor.tsx");

  assert.match(editor, /label="Tipo resultante"[\s\S]*?readOnly\s+disabled/);
});

// --- ida y vuelta de la formula y resumen -----------------------------------------------------------------------------

test("borrador y formula son equivalentes en las 7 operaciones", () => {
  const formulas = [
    { v: 1, op: "AGE", args: [{ field: "nac" }] },
    { v: 1, op: "AGE", args: [{ field: "nac" }, { field: "ref" }] },
    { v: 1, op: "DATE_DIFF", args: [{ field: "nac" }] },
    { v: 1, op: "DATE_DIFF", args: [{ field: "nac" }, { field: "ts" }], timezone: "UTC" },
    { v: 1, op: "CONCAT", args: [{ field: "nombre" }, { sep: ", " }, { field: "cant" }], null_as_empty: true },
    { v: 1, op: "ADD", args: [{ field: "cant" }, { number: "1" }] },
    { v: 1, op: "SUBTRACT", args: [{ number: "1" }, { field: "cant" }] },
    { v: 1, op: "MULTIPLY", args: [{ field: "prec" }, { field: "cant" }] },
    { v: 1, op: "DIVIDE", args: [{ field: "prec" }, { number: "4" }] },
  ];

  for (const formula of formulas) {
    assert.deepEqual(buildFormula(draftFromFormula(formula)), formula, JSON.stringify(formula));
  }
});

test("el resumen de una formula usa nombres y no depende de la zona", () => {
  const nameOf = (id) => id.toUpperCase();

  assert.equal(formulaSummary({ v: 1, op: "AGE", args: [{ field: "nac" }] }, nameOf), "Edad desde fecha: NAC → hoy");
  assert.equal(formulaSummary({ v: 1, op: "MULTIPLY", args: [{ field: "prec" }, { field: "cant" }] }, nameOf), "Multiplicar: PREC × CANT");
  assert.equal(formulaSummary({ v: 1, op: "CONCAT", args: [{ field: "nombre" }, { sep: " " }, { field: "cant" }] }, nameOf), 'Concatenar texto: NOMBRE + " " + CANT');
});

// --- edicion y bloqueo de conversiones ------------------------------------------------------------------------------

test("editar un calculado cambia etiqueta, orden y formula; el tipo y obligatorio son de solo lectura", () => {
  const form = source("components/EditCatalogFieldForm.tsx");

  assert.match(form, /const isCalculated = field\.calculado === true;/);
  assert.match(form, /label="Tipo resultante"[\s\S]*?readOnly\s+disabled/);
  // Obligatorio es el interruptor compartido, apagado y bloqueado en un calculado.
  assert.match(form, /<FieldAdditionalSettings[\s\S]*?calculated=\{isCalculated\}/);
  assert.match(source("components/FieldAdditionalSettings.tsx"), /checked=\{calculated \|\| imageBlocked \? false : obligatorio\}\s*onChange=\{onObligatorioChange\}\s*disabled=\{disabled \|\| calculated \|\| imageBlocked\}/);
  // Un calculado no manda tipo ni obligatorio (el payload vive en lib/fieldEdit.ts).
  const lib = source("lib/fieldEdit.ts");
  const calculatedBranch = lib.slice(lib.indexOf("if (input.isCalculated) {"), lib.indexOf("return { payload: { etiqueta: input.etiqueta, tipo:"));

  assert.doesNotMatch(calculatedBranch, /tipo:|obligatorio:/);
  assert.match(calculatedBranch, /\.\.\.\(input\.formulaChanged \? \{ calculo: buildFormula\(input\.draft\) \} : \{\}\)/);
});

test("la conversion normal <-> calculado esta bloqueada tambien en la interfaz", () => {
  const edit = source("components/EditCatalogFieldForm.tsx");
  const create = source("components/NewCatalogFieldForm.tsx");

  assert.match(edit, /MSG_CALCULATED_CONVERSION/);
  assert.match(MSG_CALCULATED_CONVERSION, /crea un campo nuevo/);
  assert.doesNotMatch(edit, /type="radio"|name=\{`kind-/);                 // sin control para cambiar de naturaleza
  assert.doesNotMatch(edit, /calculo: null/);                               // jamas se manda calculo null
  assert.match(source("components/CatalogFieldEditor.tsx"), /<SegmentedControl/);             // solo se elige al CREAR una fila nueva
  assert.doesNotMatch(edit, /SegmentedControl/);
  assert.match(create, /CatalogFieldEditor/);
});

test("la formula solo la editan quienes la reciben: sin `calculo` se avisa y no se asume", () => {
  const edit = source("components/EditCatalogFieldForm.tsx");
  const list = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.match(edit, /const formula = field\.calculo && field\.calculo\.op !== "LOOKUP" \? field\.calculo : null;/);
  assert.match(edit, /La fórmula solo la ven y la editan los administradores\./);
  assert.match(edit, /Para cambiar el cruce, quita este campo y créalo de nuevo\./);
  assert.match(list, /formulaText: field\.calculo \? formulaSummary\(field\.calculo, nameOf\) : null/);
});

// --- indicadores ---------------------------------------------------------------------------------------------------------------

test("el indicador de campo calculado no depende solo del color y no reemplaza al tipo", () => {
  const badge = source("components/ui/CalculatedBadge.tsx");
  const list = source("components/CatalogFieldsTable.tsx");

  assert.match(badge, />\s*fx\s*</);
  assert.match(badge, /Calculado/);
  assert.match(badge, /sr-only">Campo calculado/);
  assert.match(list, /<FieldTypeBadge tipo=\{field\.tipo\} \/>\s*\{field\.calculado && <CalculatedBadge \/>\}/);
  assert.doesNotMatch(source("components/ui/FieldTypeBadge.tsx"), /Calculado/);
});

// --- registros --------------------------------------------------------------------------------------------------------------

test("crear y editar registros: un calculado no se captura ni viaja en el payload", () => {
  const form = source("components/DynamicRecordForm.tsx");

  assert.match(form, /for \(const field of fields\) \{\s*\/\/[^\n]*\n\s*if \(field\.calculado\) \{\s*continue;\s*\}/);

  const block = form.slice(form.indexOf("if (field.calculado) {\n                const hasValue"), form.indexOf("const limited = LIMITED_TYPES.includes(fieldType);"));

  assert.match(block, /readOnly/);
  assert.match(block, /disabled/);
  assert.match(block, /aria-readonly="true"/);
  assert.doesNotMatch(block, /\bname=/);                                      // sin `name`: no viaja en el FormData
  assert.match(block, /<CalculatedBadge \/>/);
  assert.match(form, /\.filter\(\(field\) =>\s*!field\.calculado &&/);        // tampoco entra al estado de campos limitados
  assert.match(form, /!field\.calculado &&\s*errorOf/);                       // ni bloquea el envio con errores de entrada
});

test("al guardar se vuelve a leer el registro: el valor calculado nunca se calcula en JavaScript", () => {
  const form = source("components/DynamicRecordForm.tsx");
  const lib = source("lib/calculatedFields.ts");

  assert.match(form, /router\.push\(/);
  assert.match(form, /router\.refresh\(\);/);
  assert.doesNotMatch(form + lib, /getFullYear|DATE_DIFF\(|Date\.now\(|new Date\(/);
});

test("la tabla de registros marca la columna calculada y conserva sus filtros", () => {
  const table = source("components/RecordsTable.tsx");

  assert.match(table, /\{field\.calculado && <CalculatedBadge compact \/>\}/);
  assert.match(table, /field\.tipo\.toUpperCase\(\) !== "IMAGEN" &&/);        // el filtro sigue por tipo inferido (INT64 -> numerico), sin tipo especial
  assert.doesNotMatch(table, /"CALCULATED"|'CALCULATED'/);
});

// --- importacion ---------------------------------------------------------------------------------------------------------

test("importacion: los calculados no son columnas esperadas ni claves de duplicados", () => {
  const all = [field("a", "STRING"), field("b", "INT64", { calculado: true }), field("c", "DATE")];

  assert.deepEqual(importableFields(all).map((f) => f.campo_id), ["a", "c"]);
  assert.deepEqual(capturableFields(all).map((f) => f.campo_id), ["a", "c"]);
  assert.deepEqual(calculatedFieldsOf(all).map((f) => f.campo_id), ["b"]);
  assert.equal(isCalculatedField(all[1]), true);
  assert.equal(isCalculatedField(all[0]), false);

  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/import/page.tsx");
  const form = source("components/ImportRecordsForm.tsx");

  assert.match(page, /const fields = importableFields\(activeFields\);/);
  assert.match(page, /calculatedFields=\{calculated\.map/);
  assert.match(form, /const selectableKeys = keyOptions\.filter\(\(option\) => !calculatedNames\.has\(option\.nombre_campo\)\);/);
  assert.match(form, /\{selectableKeys\.map\(\(option\) => \(/);
  assert.match(form, /keyFields\.filter\(\(name\) => !calculatedNames\.has\(name\)\)/);   // tambien al enviar
  assert.match(form, /if \(calculatedNames\.has\(name\)\) \{\s*return;\s*\}/);
});

test("importacion: la nota de campos calculados se muestra y el error 400 del backend se ve", () => {
  const form = source("components/ImportRecordsForm.tsx");

  assert.match(MSG_IMPORT_CALCULATED_NOTE, /se generan automáticamente y no deben incluirse en el archivo/);
  assert.match(form, /\{MSG_IMPORT_CALCULATED_NOTE\}/);
  assert.match(form, /readTemporalFailure\(response, "No se pudo importar el archivo"\)/);
  assert.match(form, /\{error && \(\s*<Alert tone="danger">\s*\{error\}/);
});

test("el catalogo se crea sin campos calculados: no tienen campo_id hasta guardarse", () => {
  assert.doesNotMatch(source("components/NewCatalogForm.tsx"), /calcul/i);
  assert.match(source("lib/calculatedFields.ts"), /se agrega DESPUES de crear los campos normales/);
});

// --- exportacion -----------------------------------------------------------------------------------------------------------

test("exportar: los calculados salen como valor final y el aviso aclara que el archivo no es reimportable", () => {
  const button = source("components/ExportButton.tsx");
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(page, /calculado: field\.calculado,/);
  assert.match(button, /const hasCalculated = columns\.some\(\(column\) => column\.calculado === true\);/);
  assert.match(button, /\{hasCalculated \? \(/);
  assert.match(MSG_EXPORT_NOT_IMPORTABLE, /plantilla de importación/);
  assert.match(MSG_EXPORT_NOT_IMPORTABLE, /valor final|valores finales|su valor final/);
  // Sin calculados el aviso de siempre se conserva tal cual.
  assert.match(button, /Para volver a importar el archivo con &quot;actualizar&quot;, exporta todas las columnas\./);
});

// --- estado de la tabla ---------------------------------------------------------------------------------------------------

test("el estado de la tabla acepta la vista de campos calculados sin romper el contrato anterior", () => {
  const legacy = { exists: true, synchronized: true, pending: false, missing_columns: [], type_mismatches: [], physical_fields: ["A"] };

  assert.deepEqual(parseTableSyncStatus(legacy), legacy);

  const withView = parseTableSyncStatus({ ...legacy, synchronized: false, pending: true, view_required: true, view_exists: true, view_synced: false, view_pending: true, extra: 1 });

  assert.equal(withView.view_pending, true);
  assert.equal(withView.view_required, true);
  assert.equal("extra" in withView, false);
  assert.equal(pendingMessage(withView), MSG_PENDING_VIEW);
  assert.equal(pendingMessage({ ...withView, missing_columns: ["X"] }), MSG_PENDING_UPDATE);
  assert.equal(parseTableSyncStatus({ ...legacy, view_pending: "si" }).view_pending, undefined);
});

// --- fase 5: cambio de operacion en el editor ----------------------------------------------------------------------------

const F = (campoId) => ({ kind: "field", campoId });
const N = (text) => ({ kind: "number", text });

test("aritmetica -> aritmetica conserva los operandos validos y actualiza el tipo resultante", () => {
  const multiply = draft("MULTIPLY", { left: F("prec"), right: F("cant") });

  for (const op of ["ADD", "SUBTRACT", "DIVIDE", "MULTIPLY"]) {
    const next = transitionDraft(multiply, op, FIELDS);

    assert.equal(next.op, op);
    assert.deepEqual([next.left, next.right], [F("prec"), F("cant")], op);
    assert.deepEqual(validateDraft(next, FIELDS), [], op);
  }

  assert.equal(resultTypeOf(transitionDraft(multiply, "DIVIDE", FIELDS), FIELDS), "NUMERIC");
  assert.equal(resultTypeOf(transitionDraft(draft("MULTIPLY", { left: F("cant"), right: F("cant") }), "ADD", FIELDS), FIELDS), "INT64");
});

test("los literales numericos tambien se conservan entre operaciones aritmeticas", () => {
  const next = transitionDraft(draft("ADD", { left: F("cant"), right: N("1.16") }), "MULTIPLY", FIELDS);

  assert.deepEqual([next.left, next.right], [F("cant"), N("1.16")]);
  assert.equal(resultTypeOf(next, FIELDS), "NUMERIC");
});

test("AGE <-> DATE_DIFF conserva el campo origen y la referencia; cambiar a otra familia pide operandos nuevos", () => {
  const age = draft("AGE", { source: "nac", reference: "ref" });
  const diff = transitionDraft(age, "DATE_DIFF", FIELDS);

  assert.deepEqual([diff.op, diff.source, diff.reference], ["DATE_DIFF", "nac", "ref"]);
  assert.deepEqual(validateDraft(diff, FIELDS), []);
  assert.deepEqual(transitionDraft(diff, "AGE", FIELDS).source, "nac");

  const toMultiply = transitionDraft(age, "MULTIPLY", FIELDS);

  assert.ok(validateDraft(toMultiply, FIELDS).length > 0);                      // el estado invalido NO queda oculto
  assert.equal(resultTypeOf(toMultiply, FIELDS), null);                         // y el tipo resultante no se inventa
});

test("lo que la nueva operacion vuelve invalido se limpia solo en los espacios afectados", () => {
  // CANTIDAD (INT64) es valido para CONCAT pero no para AGE; FECHA no es valida para aritmetica.
  const concat = draft("CONCAT", { parts: parts("nombre", { sep: " " }, "cant") });
  const toAge = transitionDraft(concat, "AGE", FIELDS);

  assert.equal(toAge.source, "");
  assert.deepEqual(toAge.parts, concat.parts);                                   // lo de CONCAT no se toca: volver lo recupera
  assert.deepEqual(transitionDraft(toAge, "CONCAT", FIELDS).parts, concat.parts);
  assert.ok(validateDraft(toAge, FIELDS).length > 0);

  const dateToMath = transitionDraft(draft("ADD", { left: F("nac"), right: N("1") }), "SUBTRACT", FIELDS);

  assert.deepEqual(dateToMath.left, F(""));                                       // un campo no numerico no sobrevive
  assert.ok(validateDraft(dateToMath, FIELDS).length > 0);

  const concatToMath = transitionDraft(draft("CONCAT", { parts: parts("nombre", { sep: " " }, "cant") }), "CONCAT", FIELDS);

  assert.deepEqual(concatToMath.parts, parts("nombre", { sep: " " }, "cant"));
});

test("CONCAT -> AGE -> CONCAT y la zona de AGE/DATE_DIFF", () => {
  const withZone = draft("AGE", { source: "nac", timezone: "America/Tijuana" });

  assert.equal(transitionDraft(withZone, "DATE_DIFF", FIELDS).timezone, "America/Tijuana");
  assert.equal(transitionDraft(withZone, "CONCAT", FIELDS).timezone, undefined);
  assert.equal(transitionDraft(transitionDraft(withZone, "ADD", FIELDS), "AGE", FIELDS).timezone, undefined);
});

test("una formula incompleta nunca se envia: el formulario valida antes de mandar", () => {
  const create = source("components/NewCatalogFieldForm.tsx");
  const edit = source("components/EditCatalogFieldForm.tsx");

  // Paso E: el guardado por lote vive en lib/fieldBuilder.ts (submitBatch); valida TODO antes de enviar y el formulario solo aporta la solicitud real.
  const builder = source("lib/fieldBuilder.ts");

  assert.ok(builder.indexOf("firstInvalidRow(rows, fields)") < builder.indexOf("await post(buildBatchPayload(rows))"));
  assert.match(builder, /if \(invalid\) \{\s*return \{ outcome: "invalid", rows: \[\.\.\.rows\], firstInvalidId: invalid\.row\.id \};/);
  assert.match(create, /body: JSON\.stringify\(payload\)/);
  // Edicion: la formula cambiada e incompleta se rechaza en lib/fieldEdit.ts antes de enviar y el formulario muestra el problema.
  assert.match(source("lib/fieldEdit.ts"), /if \(problems\.length > 0\) \{\s*return \{ error: problems\[0\] \};/);
  assert.match(edit, /setError\(result\.message\)/);
  assert.match(source("components/CalculatedFormulaEditor.tsx"), /onChange\(transitionDraft\(draft, op, fields\)\)/);
});

test("QA visual: la vista desactualizada (409) no se presenta como catalogo sin inicializar y ofrece Actualizar tabla", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(page, /viewStale = state === "viewStale";/);
  assert.match(page, /Los campos calculados no están al día/);
  assert.match(page, /<CreateTableButton catalogId=\{catalogId\} tableExists \/>/);
  // Exportar vive en el PageHeader y solo se dibuja cuando la tabla de registros se muestra (nunca con la tabla sin crear, sin registros ni la vista desactualizada).
  assert.match(page, /const showTable = recordsResponse !== null && !viewStale && !emptyCatalog;/);
  assert.match(page, /actions=\{\s*showTable \? \(\s*<>\s*<ExportButton/);
  // La tabla sin crear es un estado distinto, y un fallo que no es ninguno de los dos se relanza (ver apiErrorDigest.test.mjs).
  assert.match(page, /tableMissing = state === "tableMissing";/);
  assert.match(page, /if \(state === null\) \{\s*throw error;/);
});

test("QA visual: cada select del editor de formulas tiene nombre accesible (partes de CONCAT incluidas)", () => {
  const editor = source("components/CalculatedFormulaEditor.tsx");

  assert.match(editor, /ariaLabel\?: string/);
  assert.match(editor, /aria-label=\{ariaLabel\}/);
  assert.match(editor, /`Campo de la parte \$\{index \+ 1\}`/);
  assert.match(editor, /`Tipo de la parte \$\{index \+ 1\}`/);
  assert.match(editor, /`Separador de la parte \$\{index \+ 1\}`/);
});