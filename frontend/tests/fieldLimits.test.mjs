// Limites de entrada de los campos de un catalogo (STRING 120 caracteres, INT64/NUMERIC 12 digitos): logica pura y comprobaciones del formulario (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  MSG_NOT_INTEGER,
  MSG_NOT_NUMBER,
  NUMERIC_MAX_DIGITS,
  STRING_MAX_LENGTH,
  clampInput,
  digitCount,
  fieldInputError,
  isPlainInteger,
  isPlainNumber,
  limitExceeded,
  limitMessage,
  maxLengthNotice,
  needsValidation,
  parseNumericInput,
  stringCounter,
  stringLength,
} from "../src/lib/fieldLimits.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

// Mismos casos que backend/tests/test_field_limits.py (DIGIT_VECTORS): el navegador y el servidor cuentan igual.
const DIGIT_VECTORS = [
  ["0", 0], ["-1", 1], ["1", 1], ["123.45", 5], ["-123.45", 5], ["123456789012", 12], ["-123456789012", 12], ["1234567890123", 13],
  ["1234567890.12", 12], ["-1234567890.12", 12], ["12345678901.12", 13], ["123456789012.34", 14], ["000000000001", 1],
  ["0.05", 2], ["1.50", 3], [".5", 1], ["5.", 1], ["0.0", 1], ["00012", 2], ["+5", 1], ["-0", 0], ["0.000000000001", 12],
];

test("las constantes son las acordadas", () => {
  assert.equal(STRING_MAX_LENGTH, 120);
  assert.equal(NUMERIC_MAX_DIGITS, 12);
});

// --- STRING --------------------------------------------------------------------------------------------------------------

test("STRING: 120 caracteres es valido y 121 no", () => {
  assert.equal(limitExceeded("STRING", "a".repeat(120)), null);
  assert.equal(limitExceeded("STRING", "a".repeat(121)), "length");
  assert.equal(limitExceeded("string", "a".repeat(121)), "length");
});

test("STRING: cuenta caracteres Unicode, no bytes ni unidades UTF-16", () => {
  assert.equal(stringLength("José Pérez"), 10);
  assert.equal(limitExceeded("STRING", "é".repeat(120)), null);              // 240 bytes
  assert.equal(limitExceeded("STRING", "é".repeat(121)), "length");
  assert.equal(limitExceeded("STRING", "😀".repeat(120)), null);              // 240 unidades UTF-16, 120 caracteres
  assert.equal(limitExceeded("STRING", "😀".repeat(121)), "length");
  assert.equal(limitExceeded("STRING", "日本語".repeat(40)), null);
  assert.equal(limitExceeded("STRING", "日本語".repeat(40) + "x"), "length");
  assert.equal(stringLength("😀"), 1);
});

test("STRING: no recorta ni normaliza espacios (misma medida que el backend)", () => {
  assert.equal(limitExceeded("STRING", "  " + "a".repeat(119)), "length");
  assert.equal(limitExceeded("STRING", " ".repeat(120)), null);
});

test("STRING: el contador muestra n / 120", () => {
  assert.equal(stringCounter("hola"), "4 / 120");
  assert.equal(stringCounter("😀😀"), "2 / 120");
  assert.equal(stringCounter("a".repeat(130)), "130 / 120");
});

test("STRING: pegar un texto largo se detecta igual que escribirlo (la regla es sobre el valor)", () => {
  const typed = "a".repeat(121);
  const pasted = "Lorem ipsum ".repeat(11);                                   // 132 caracteres, como desde el portapapeles

  assert.equal(fieldInputError("Nombre", "STRING", typed), 'El campo "Nombre" permite un máximo de 120 caracteres.');
  assert.equal(fieldInputError("Nombre", "STRING", pasted), 'El campo "Nombre" permite un máximo de 120 caracteres.');
  assert.equal(fieldInputError("Nombre", "STRING", "a".repeat(120)), null);
});

// --- digitos -------------------------------------------------------------------------------------------------------------

test("digitCount coincide con los casos compartidos con el backend", () => {
  for (const [text, expected] of DIGIT_VECTORS) {
    assert.equal(digitCount(text), expected, text);
  }
});

test("digitCount: lo que no es un numero plano no se cuenta", () => {
  for (const text of ["", "abc", "1e3", "1E+3", "1,5", "--1", "1.2.3", " ", "NaN", "Infinity", "12 34"]) {
    assert.equal(digitCount(text), null, text);
  }
});

test("INT64 y NUMERIC: 12 digitos si, 13 no; el signo y el punto no cuentan", () => {
  for (const type of ["INT64", "NUMERIC"]) {
    for (const [text, digits] of DIGIT_VECTORS) {
      assert.equal(limitExceeded(type, text), digits > 12 ? "digits" : null, `${type} ${text}`);
    }
  }
});

test("numericos negativos y decimales", () => {
  assert.equal(limitExceeded("INT64", "-123456789012"), null);
  assert.equal(limitExceeded("INT64", "-1234567890123"), "digits");
  assert.equal(limitExceeded("NUMERIC", "-1234567890.12"), null);
  assert.equal(limitExceeded("NUMERIC", "-12345678901.12"), "digits");
  assert.equal(limitExceeded("NUMERIC", "123.45"), null);
  assert.equal(limitExceeded("NUMERIC", "-123.45"), null);
  assert.equal(limitExceeded("NUMERIC", "0"), null);
  assert.equal(limitExceeded("INT64", "-1"), null);
});

test("pegar un numero largo se detecta igual que escribirlo", () => {
  assert.equal(fieldInputError("Edad", "INT64", "1234567890123"), 'El campo "Edad" permite un máximo de 12 dígitos.');
  assert.equal(fieldInputError("Sueldo", "NUMERIC", "12345678901.12"), 'El campo "Sueldo" permite un máximo de 12 dígitos.');
  assert.equal(fieldInputError("Sueldo", "NUMERIC", "1234567890.12"), null);
});

test("el mensaje numerico dice digitos, no caracteres", () => {
  assert.equal(limitMessage("EDAD", "digits"), 'El campo "EDAD" permite un máximo de 12 dígitos.');
  assert.doesNotMatch(limitMessage("EDAD", "digits"), /caracteres/);
  assert.equal(limitMessage("NOMBRE", "length"), 'El campo "NOMBRE" permite un máximo de 120 caracteres.');
});

test("otros tipos no tienen limite", () => {
  for (const type of ["BOOL", "DATE", "DATETIME", "TIMESTAMP", "IMAGEN", "INTEGER", "DECIMAL", ""]) {
    assert.equal(limitExceeded(type, "9".repeat(500)), null, type);
  }
});

// --- formato numerico ---------------------------------------------------------------------------------------------------

test("la interfaz no acepta notacion cientifica y no convierte en silencio", () => {
  assert.equal(isPlainInteger("1e3"), false);
  assert.equal(isPlainNumber("1e3"), false);
  assert.deepEqual(parseNumericInput("INT64", "1e3"), { ok: false, message: MSG_NOT_INTEGER });          // antes parseInt("1e3") enviaba 1
  assert.deepEqual(parseNumericInput("INT64", "12.5"), { ok: false, message: MSG_NOT_INTEGER });
  assert.deepEqual(parseNumericInput("NUMERIC", "1e999"), { ok: false, message: MSG_NOT_NUMBER });
  assert.deepEqual(parseNumericInput("NUMERIC", "abc"), { ok: false, message: MSG_NOT_NUMBER });
});

test("un entero o decimal valido se envia como numero exacto, con signo y punto", () => {
  assert.deepEqual(parseNumericInput("INT64", "123456789012"), { ok: true, value: 123456789012 });
  assert.deepEqual(parseNumericInput("INT64", "-5"), { ok: true, value: -5 });
  assert.deepEqual(parseNumericInput("NUMERIC", "1234567890.12"), { ok: true, value: 1234567890.12 });
  assert.deepEqual(parseNumericInput("NUMERIC", "-123.45"), { ok: true, value: -123.45 });
  assert.deepEqual(parseNumericInput("NUMERIC", ".5"), { ok: true, value: 0.5 });
});

test("con 12 digitos el numero cabe exacto en un double (la razon del limite)", () => {
  for (const text of ["999999999999", "-999999999999", "1234567890.12", "123456789012"]) {
    assert.equal(String(Number(text)), text);
  }
});

test("fieldInputError: vacio no es un error de limite; texto con formato invalido explica el formato", () => {
  assert.equal(fieldInputError("Edad", "INT64", ""), null);
  assert.equal(fieldInputError("Edad", "INT64", "  "), null);
  assert.equal(fieldInputError("Edad", "INT64", "1e3"), MSG_NOT_INTEGER);
  assert.equal(fieldInputError("Fecha", "DATE", "9".repeat(300)), null);
  assert.equal(fieldInputError("Activo", "BOOL", "true"), null);
});

// --- edicion y datos anteriores -----------------------------------------------------------------------------------------

test("en una edicion solo se valida lo que cambio (un dato anterior al limite no obliga a corregirlo)", () => {
  const legacy = "d".repeat(150);

  assert.equal(needsValidation("edit", legacy, legacy), false);
  assert.equal(needsValidation("edit", legacy + "x", legacy), true);
  assert.equal(needsValidation("create", legacy, legacy), true);
  assert.equal(needsValidation("create", "", ""), true);
});

// --- el formulario -----------------------------------------------------------------------------------------------------

test("el formulario valida el VALOR (escribir, pegar, autocompletar) y de nuevo al enviar, no teclas", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /onChange=\{\(event\) => \{/);
  assert.match(code, /errorOf\(field, text\)/);
  assert.match(code, /const problem = errorOf\(field, text\)/);                // al enviar
  assert.doesNotMatch(code, /onKeyDown|onKeyPress|onKeyUp|keyCode|event\.key\b/);
});

test("no se usa el atributo nativo maxLength en STRING: cuenta unidades UTF-16 y el limite es en caracteres Unicode", () => {
  assert.doesNotMatch(source("components/DynamicRecordForm.tsx"), /maxLength=/);
  assert.match(source("components/DynamicRecordForm.tsx"), /clampInput\(typed, text, event\.target\.selectionStart\)/);
});

test("el aviso local de maximo existe y el contador acepta otro limite", () => {
  assert.equal(maxLengthNotice(), "Máximo 120 caracteres.");
  assert.equal(maxLengthNotice(20), "Máximo 20 caracteres.");
  assert.equal(stringCounter("abc"), "3 / 120");
  assert.equal(stringCounter("abc", 20), "3 / 20");
});

// --- limite de captura (clampInput) --------------------------------------------------------------------------------------

const typeAtEnd = (previous, char, max) => clampInput(previous + char, previous, previous.length + char.length, max);

test("119 caracteres: se puede escribir el 120", () => {
  const result = typeAtEnd("a".repeat(119), "b");

  assert.equal(stringLength(result.value), 120);
  assert.equal(result.clamped, false);
});

test("120 caracteres: se acepta el valor y NO se acepta el 121", () => {
  assert.deepEqual(clampInput("a".repeat(120), "a".repeat(119), 120), { value: "a".repeat(120), caret: 120, clamped: false });

  const blocked = typeAtEnd("a".repeat(120), "x");

  assert.equal(blocked.value, "a".repeat(120));
  assert.equal(blocked.clamped, true);
});

test("pegar 200 caracteres en un campo vacio deja como maximo 120 (el estado, no solo lo que se ve)", () => {
  const pasted = "p".repeat(200);
  const result = clampInput(pasted, "", pasted.length);

  assert.equal(stringLength(result.value), 120);
  assert.equal(result.value, "p".repeat(120));
  assert.equal(result.clamped, true);
  assert.equal(result.caret, 120);
});

test("escribir 132 caracteres de uno en uno captura 120", () => {
  let value = "";

  for (let i = 0; i < 132; i += 1) {
    value = typeAtEnd(value, "x").value;
  }

  assert.equal(stringLength(value), 120);
});

test("escribir en medio de un valor lleno no borra su ultimo caracter: se descarta lo insertado", () => {
  const previous = "a".repeat(30) + "FIN";                    // 33

  const midInsert = clampInput("a".repeat(15) + "Z" + "a".repeat(15) + "FIN", previous, 16, 33);

  assert.equal(midInsert.value, previous, "el caracter nuevo se descarta, el final intacto");
  assert.equal(midInsert.caret, 15);
});

test("pegar en medio recorta solo el texto pegado y deja el cursor tras lo que cabe", () => {
  const previous = "ab" + "c".repeat(110) + "yz";               // 114
  const pasted = "1234567890";                                 // cabe 6
  const next = "ab" + pasted + "c".repeat(110) + "yz";          // 124 -> excede 4
  const result = clampInput(next, previous, 2 + pasted.length);

  assert.equal(result.value, "ab" + "123456" + "c".repeat(110) + "yz");
  assert.equal(stringLength(result.value), 120);
  assert.equal(result.caret, 2 + 6);
});

test("autocompletar (sustituye todo el valor) se recorta al maximo", () => {
  const result = clampInput("autocompletado ".repeat(10), "", null);

  assert.equal(stringLength(result.value), 120);
  assert.equal(result.clamped, true);
});

test("el limite se mide en caracteres Unicode, como el backend: 120 emoji caben y el 121 no", () => {
  const sixty = "😀".repeat(120);                               // 240 unidades UTF-16

  assert.equal(clampInput(sixty, "😀".repeat(119), sixty.length).clamped, false);

  const blocked = clampInput(sixty + "😀", sixty, sixty.length + 2);

  assert.equal(blocked.value, sixty);
  assert.equal(blocked.clamped, true);
  assert.equal(Array.from(blocked.value).length, 120);
});

test("un recorte nunca parte un par sustituto", () => {
  const result = clampInput("a".repeat(119) + "😀😀", "a".repeat(119), 119 + 4);

  assert.equal(result.value, "a".repeat(119) + "😀");
  assert.doesNotMatch(result.value, /[\ud800-\udbff](?![\udc00-\udfff])/);
});

test("campos con limites distintos respetan cada uno el suyo (no esta fijo en 60)", () => {
  const fieldA = 20;
  const fieldB = 60;
  const text = "t".repeat(45);

  assert.equal(stringLength(clampInput(text, "", text.length, fieldA).value), 20);
  assert.equal(stringLength(clampInput(text, "", text.length, fieldB).value), 45);
  assert.equal(limitExceeded("STRING", "t".repeat(21), fieldA), "length");
  assert.equal(limitExceeded("STRING", "t".repeat(21), fieldB), null);
  assert.equal(fieldInputError("Nombre", "STRING", "t".repeat(21), fieldA), 'El campo "Nombre" permite un máximo de 20 caracteres.');
  assert.equal(fieldInputError("Nombre", "STRING", "t".repeat(21), fieldB), null);
});

test("edicion: un registro existente tiene el mismo limite al agregar texto", () => {
  const stored = "e".repeat(115);
  const grow = clampInput(stored + "x".repeat(20), stored, stored.length + 20);

  assert.equal(stringLength(grow.value), 120);
  assert.equal(grow.clamped, true);
  assert.equal(fieldInputError("Campo", "STRING", grow.value), null);
});

test("edicion: un dato anterior al limite no se trunca y solo se impide que crezca; reducirlo es libre", () => {
  const legacy = "L".repeat(130);

  assert.equal(clampInput(legacy + "x", legacy, 131).value, legacy);                 // no crece
  assert.equal(clampInput(legacy.slice(0, 125), legacy, 125).value, "L".repeat(125));   // reducir: sin tocar
  assert.equal(clampInput(legacy, legacy, 130).clamped, false);                        // sin cambios
});

test("valor vacio: sin cambios de comportamiento", () => {
  assert.deepEqual(clampInput("", "abc", 0), { value: "", caret: 0, clamped: false });
  assert.deepEqual(clampInput("", "", null), { value: "", caret: 0, clamped: false });
  assert.equal(fieldInputError("Campo", "STRING", ""), null);
});

test("no se recortan espacios: se cuentan igual que el backend (sin trim)", () => {
  const spaces = " ".repeat(120);

  assert.equal(clampInput(spaces, " ".repeat(119), 120).clamped, false);
  assert.equal(clampInput(spaces + " ", spaces, 121).value, spaces);
});

test("numericos y otros tipos no se recortan en el formulario", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /fieldType === "STRING"\s*\?\s*clampInput/);
  assert.match(code, /: \{ value: typed, caret: 0, clamped: false \}/);
});

test("el formulario avisa discretamente al recortar y restaura el cursor", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /maxLengthNotice\(\)/);
  assert.match(code, /setSelectionRange\(pending\.position, pending\.position\)/);
});

test("la carpeta de imagenes tambien acota la captura a su maximo", () => {
  const code = source("components/NewCatalogForm.tsx");

  assert.match(code, /maxLength=\{FOLDER_MAX_LENGTH\}/);
  assert.match(code, /clampInput\(event\.target\.value, carpetaImagenes, event\.target\.selectionStart, FOLDER_MAX_LENGTH\)/);
});

test("el formulario no se envia con un campo fuera de limite y muestra el mensaje y el contador", () => {
  const code = source("components/DynamicRecordForm.tsx");

  // UI-LOADERS-1: LoadingButton; `loading` lo deshabilita mientras guarda y `disabled` conserva los errores de campo.
  assert.match(code, /<LoadingButton type="submit" icon=\{<Save className="h-4 w-4" aria-hidden="true" \/>\} loading=\{saving && !savingAnother\} loadingLabel=\{savingLabel\} disabled=\{saving \|\| hasFieldErrors \|\| unconfirmed \|\| operationBlocked\}>/);
  assert.match(code, /error=\{fieldError\}/);
  assert.match(code, /stringCounter\(text\)/);
  assert.match(code, /setProblems\(/);
});

test("los numericos se envian con parseNumericInput (ya no parseInt / Number)", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /parseNumericInput\(fieldType, text\)/);
  assert.doesNotMatch(code, /Number\.parseInt|Number\(value\.toString/);
});

test("en una edicion solo se envian los campos cambiados y sin cambios no hay PUT", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /isUnchanged\(fieldType, text, progress\.current\.saved\[fieldName\] \?\? initialText\(fieldType, initialData\[fieldName\]\)\)/);
  assert.match(code, /Object\.keys\(payload\)\.length > 0/);
});

test("el limite no se aplica a BOOL ni a fechas ni a imagenes en el formulario", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /const LIMITED_TYPES = \["STRING", "INT64", "NUMERIC"\]/);
});

test("el frontend no repite 120 ni 12 fuera del modulo de limites", () => {
  for (const path of ["components/DynamicRecordForm.tsx"]) {
    assert.doesNotMatch(source(path), /\b60\b|\b12\b/, path);
  }
});
