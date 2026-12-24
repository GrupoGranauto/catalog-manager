import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";

import { signOutSafely } from "../src/lib/signOut.ts";

function failing(times) {
  let calls = 0;
  const run = async () => {
    calls += 1;
    if (calls <= times) throw new Error("auth/internal-error");
  };

  return { run, calls: () => calls };
}

test("cierra a la primera sin avisar", async () => {
  const attempt = failing(0);
  let notices = 0;

  assert.equal(await signOutSafely(attempt.run, { retryDelayMs: 0, notify: () => notices++ }), true);
  assert.deepEqual([attempt.calls(), notices], [1, 0]);
});

test("reintenta una vez si el almacenamiento estaba bloqueado", async () => {
  const attempt = failing(1);
  let notices = 0;

  assert.equal(await signOutSafely(attempt.run, { retryDelayMs: 0, notify: () => notices++ }), true);
  assert.deepEqual([attempt.calls(), notices], [2, 0]);
});

test("si sigue fallando no lanza: avisa una sola vez y devuelve false", async () => {
  const attempt = failing(9);
  let notices = 0;

  assert.equal(await signOutSafely(attempt.run, { retryDelayMs: 0, notify: () => notices++ }), false);
  assert.deepEqual([attempt.calls(), notices], [2, 1]);
});

test("ninguna pantalla llama a signOut sin proteccion (accountActions propaga el error a su formulario)", () => {
  const root = path.resolve(import.meta.dirname, "..", "src");
  const offenders = readdirSync(root, { recursive: true })
    .filter((file) => /\.tsx?$/.test(file) && !file.endsWith("accountActions.ts"))
    .filter((file) => /(?<!\(\) => )(?<![\w.])signOut\(auth\)/.test(readFileSync(path.join(root, file), "utf8")));

  assert.deepEqual(offenders, []);
});
