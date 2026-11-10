// Los atributos HTML `pattern` se evaluan con el flag `v` (Chrome moderno): un guion final sin escapar (`[A-Za-z0-9_-]+`) es una expresion INVALIDA y el navegador
// ignora la validacion en silencio. Esta prueba exige que todo `pattern="..."` del frontend compile con `v` y que la regla de identificadores acepte y rechace lo esperado.

import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const SRC = fileURLToPath(new URL("../src/", import.meta.url));

function sourceFiles(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);

    return statSync(path).isDirectory() ? sourceFiles(path) : /\.(tsx?|jsx?)$/.test(name) ? [path] : [];
  });
}

// Igual que el navegador: el patron se ancla con ^(?:...)$ y se compila con el flag v.
const compile = (pattern) => new RegExp(`^(?:${pattern})$`, "v");

const patterns = sourceFiles(SRC).flatMap((file) =>
  [...readFileSync(file, "utf8").matchAll(/\bpattern="([^"]*)"/g)].map((match) => ({ file: file.slice(SRC.length), pattern: match[1] })),
);

test("hay atributos pattern en el frontend (la prueba no pasa en vacio)", () => {
  assert.ok(patterns.length >= 3, `se esperaban al menos 3 patrones, hay ${patterns.length}`);
});

test("todos los atributos pattern son validos con el flag v", () => {
  for (const { file, pattern } of patterns) {
    assert.doesNotThrow(() => compile(pattern), `pattern invalido en ${file}: ${pattern}`);
  }
});

test("la regla de identificadores acepta letras, numeros, guion y guion bajo", () => {
  const identifier = patterns.filter(({ pattern }) => pattern.includes("A-Za-z0-9_"));

  assert.equal(identifier.length, 3, "nombre de campo, tabla fisica y codigo de organizacion");

  for (const { file, pattern } of identifier) {
    const rule = compile(pattern);

    // El nombre de un campo NUEVO sigue la regla estricta del backend (A-29): empieza con letra, sin guion, maximo 64. Tabla fisica y codigo de organizacion conservan la regla
    // de siempre (letras, numeros, guion y guion bajo).
    const strictFieldName = /CatalogFieldEditor\.tsx$/.test(file);

    for (const value of strictFieldName ? ["ABC", "abc_123", "A", "NUM_EMPLEADO", "A".repeat(64)] : ["ABC", "abc_123", "campo-prueba", "A", "NUM_EMPLEADO"]) {
      assert.ok(rule.test(value), `${value} debe aceptarse (${pattern})`);
    }

    for (const value of ["campo espacio", "campo$", "", "campo.punto", "campo/ruta", "ñandu", ...(strictFieldName ? ["campo-prueba", "1ABC", "_X", "A".repeat(65)] : [])]) {
      assert.ok(!rule.test(value), `${JSON.stringify(value)} debe rechazarse (${pattern})`);
    }
  }
});
