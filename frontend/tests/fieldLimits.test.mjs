// Limites de entrada de los campos de un catalogo (STRING 120 caracteres, INT64/NUMERIC 15 digitos): logica pura y comprobaciones del formulario (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  MSG_NOT_INTEGER,
  MSG_NOT_NUMBER,
  NUMERIC_MAX_DIGITS,
  STRING_MAX_LENGTH,
  digitCount,
  fieldInputError,
  isPlainInteger,
  isPlainNumber,
  limitExceeded,
  limitMessage,
  needsValidation,
  parseNumericInput,
  stringCounter,
  stringLength,
} from "../src/lib/fieldLimits.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

// Mismos casos que backend/tests/test_field_limits.py (DIGIT_VECTORS): el navegador y el servidor cuentan igual.
const DIGIT_VECTORS = [
  ["0", 0], ["-1", 1], ["1", 1], ["123.45", 5], ["-123.45", 5], ["123456789012345", 15], ["-123456789012345", 15], ["1234567890123456", 16],
  ["1234567890.12345", 15], ["-1234567890.12345", 15], ["12345678901.12345", 16], ["123456789012345.67", 17], ["000000000000001", 1],
  ["0.05", 2], ["1.50", 3], [".5", 1], ["5.", 1], ["0.0", 1], ["00012", 2], ["+5", 1], ["-0", 0], ["0.000000000000001", 15],
];

test("las constantes son las acordadas", () => {
  assert.equal(STRING_MAX_LENGTH, 120);
  assert.equal(NUMERIC_MAX_DIGITS, 15);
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

test("INT64 y NUMERIC: 15 digitos si, 16 no; el signo y el punto no cuentan", () => {
  for (const type of ["INT64", "NUMERIC"]) {
    for (const [text, digits] of DIGIT_VECTORS) {
      assert.equal(limitExceeded(type, text), digits > 15 ? "digits" : null, `${type} ${text}`);
    }
  }
});

test("numericos negativos y decimales", () => {
  assert.equal(limitExceeded("INT64", "-123456789012345"), null);
  assert.equal(limitExceeded("INT64", "-1234567890123456"), "digits");
  assert.equal(limitExceeded("NUMERIC", "-1234567890.12345"), null);
  assert.equal(limitExceeded("NUMERIC", "-12345678901.12345"), "digits");
  assert.equal(limitExceeded("NUMERIC", "123.45"), null);
  assert.equal(limitExceeded("NUMERIC", "-123.45"), null);
  assert.equal(limitExceeded("NUMERIC", "0"), null);
  assert.equal(limitExceeded("INT64", "-1"), null);
});

test("pegar un numero largo se detecta igual que escribirlo", () => {
  assert.equal(fieldInputError("Edad", "INT64", "1234567890123456"), 'El campo "Edad" permite un máximo de 15 dígitos.');
  assert.equal(fieldInputError("Sueldo", "NUMERIC", "12345678901.12345"), 'El campo "Sueldo" permite un máximo de 15 dígitos.');
  assert.equal(fieldInputError("Sueldo", "NUMERIC", "1234567890.12345"), null);
});

test("el mensaje numerico dice digitos, no caracteres", () => {
  assert.equal(limitMessage("EDAD", "digits"), 'El campo "EDAD" permite un máximo de 15 dígitos.');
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
  assert.deepEqual(parseNumericInput("INT64", "123456789012345"), { ok: true, value: 123456789012345 });
  assert.deepEqual(parseNumericInput("INT64", "-5"), { ok: true, value: -5 });
  assert.deepEqual(parseNumericInput("NUMERIC", "1234567890.12345"), { ok: true, value: 1234567890.12345 });
  assert.deepEqual(parseNumericInput("NUMERIC", "-123.45"), { ok: true, value: -123.45 });
  assert.deepEqual(parseNumericInput("NUMERIC", ".5"), { ok: true, value: 0.5 });
});

test("con 15 digitos el numero cabe exacto en un double (la razon del limite)", () => {
  for (const text of ["999999999999999", "-999999999999999", "1234567890.12345", "123456789012345"]) {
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

test("no se usa maxLength: el navegador truncaria en silencio un texto pegado", () => {
  assert.doesNotMatch(source("components/DynamicRecordForm.tsx"), /maxLength/);
});

test("el formulario no se envia con un campo fuera de limite y muestra el mensaje y el contador", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /disabled=\{saving \|\| hasFieldErrors\}/);
  assert.match(code, /error=\{fieldError\}/);
  assert.match(code, /stringCounter\(text\)/);
  assert.match(code, /setError\(problems\[0\]\)/);
});

test("los numericos se envian con parseNumericInput (ya no parseInt / Number)", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /parseNumericInput\(fieldType, text\)/);
  assert.doesNotMatch(code, /Number\.parseInt|Number\(value\.toString/);
});

test("en una edicion solo se envian los campos cambiados y sin cambios no hay PUT", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /text === initialText\(fieldType, initialData\[fieldName\]\)/);
  assert.match(code, /Object\.keys\(payload\)\.length > 0/);
});

test("el limite no se aplica a BOOL ni a fechas ni a imagenes en el formulario", () => {
  const code = source("components/DynamicRecordForm.tsx");

  assert.match(code, /const LIMITED_TYPES = \["STRING", "INT64", "NUMERIC"\]/);
});

test("el frontend no repite 120 ni 15 fuera del modulo de limites", () => {
  for (const path of ["components/DynamicRecordForm.tsx"]) {
    assert.doesNotMatch(source(path), /\b120\b|\b15\b/, path);
  }
});
