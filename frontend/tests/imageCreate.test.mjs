// E3.2: claves y espera del alta con foto diferida. Servidor simulado, sin red ni reloj real.
import assert from "node:assert/strict";
import { test } from "node:test";

import { loadTsx } from "./helpers/loadTsx.mjs";

const lib = await loadTsx("@/lib/imageCreate");

const photo = { name: "a.png", size: 10, lastModified: 1 };
const sequence = () => { let n = 0; return () => `k${++n}`; };

function api(overrides = {}) {
  let time = 0;
  const calls = { send: [], status: 0, slept: 0 };
  const base = {
    send: async (key, replaces) => { calls.send.push([key, replaces]); return { status: 202, body: {} }; },
    status: async () => { calls.status++; return { state: "received" }; },
    sleep: async (ms) => { calls.slept++; time += ms; },
    now: () => time,
  };

  return { api: { ...base, ...overrides }, calls };
}

test("mismos datos y foto conservan la clave; cambiar algo genera otra y sustituye a la anterior", () => {
  const keys = new lib.ImageCreateKeys(sequence());
  const a = lib.fingerprint({ NOMBRE: "ANA" }, photo);
  assert.deepEqual(keys.next(a), { key: "k1", replaces: null });
  assert.deepEqual(keys.next(a), { key: "k1", replaces: null });
  const b = lib.fingerprint({ NOMBRE: "ANITA" }, photo);
  assert.deepEqual(keys.next(b), { key: "k2", replaces: "k1" });
  assert.deepEqual(keys.next(b), { key: "k2", replaces: "k1" });
  assert.deepEqual(keys.next(lib.fingerprint({ NOMBRE: "ANITA" }, { ...photo, size: 11 })), { key: "k3", replaces: "k2" });
});

test("el orden de los campos no cambia la huella", () => {
  assert.equal(lib.fingerprint({ A: "1", B: "2" }, photo), lib.fingerprint({ B: "2", A: "1" }, photo));
});

test("un formulario recuperado reutiliza su clave solo si no cambia; si cambia, la sustituye", () => {
  const keys = new lib.ImageCreateKeys(sequence());
  const a = lib.fingerprint({ NOMBRE: "ANA" }, photo);
  keys.adoptRecovered("viejo", a);
  assert.deepEqual(keys.next(a), { key: "viejo", replaces: null });
  assert.deepEqual(keys.next(lib.fingerprint({ NOMBRE: "OTRA" }, photo)), { key: "k1", replaces: "viejo" });
});

test("200 es guardado y 202 espera hasta confirmar sin reenviar", async () => {
  const done = api({ status: async () => ({ state: "succeeded", registroId: "r1" }) });
  assert.deepEqual(await lib.submitDeferred(done.api, "k", null), { kind: "saved", registroId: "r1" });
  assert.equal(done.calls.send.length, 1);
});

test("si sigue en curso al limite avisa que se sigue guardando, sin reenviar", async () => {
  const slow = api();
  const result = await lib.submitDeferred(slow.api, "k", null);
  assert.deepEqual(result, { kind: "pending", message: lib.MSG_STILL_SAVING });
  assert.equal(slow.calls.send.length, 1);
  assert.ok(slow.calls.slept <= lib.POLL_LIMIT_MS / lib.POLL_INTERVAL_MS + 1);
});

test("un fallo de red al enviar es incierto y conserva la clave; al consultar sigue esperando", async () => {
  const lost = api({ send: async () => { throw new Error("red"); } });
  assert.equal((await lib.submitDeferred(lost.api, "k", null)).kind, "pending");
  let calls = 0;
  const flaky = api({ status: async () => { if (++calls < 3) throw new Error("red"); return { state: "succeeded", registroId: "r" }; } });
  assert.equal((await lib.submitDeferred(flaky.api, "k", null)).kind, "saved");
});

test("recuperable y definitivo se distinguen", async () => {
  const retry = api({ status: async () => ({ state: "retryable", action: "edit", code: "NAME_CONFLICT", message: "m" }) });
  assert.deepEqual(await lib.submitDeferred(retry.api, "k", null), { kind: "retryable", action: "edit", message: "m", key: "k" });
  const failed = api({ status: async () => ({ state: "failed", code: "EXPIRED", message: "x" }) });
  assert.deepEqual(await lib.submitDeferred(failed.api, "k", null), { kind: "failed", message: "x" });
});

test("rechazos del servidor: validacion es definitiva y 503 es incierto", async () => {
  const bad = api({ send: async () => ({ status: 409, body: { detail: { message: "nombre" } } }) });
  assert.deepEqual(await lib.submitDeferred(bad.api, "k", null), { kind: "rejected", status: 409, message: "nombre" });
  const down = api({ send: async () => ({ status: 503, body: null }) });
  assert.equal((await lib.submitDeferred(down.api, "k", null)).kind, "pending");
});

test("parseView interpreta la respuesta del backend", () => {
  assert.deepEqual(lib.parseView({ operation: { state: "succeeded" }, registro_id: "r" }), { state: "succeeded", registroId: "r" });
  assert.deepEqual(lib.parseView({ operation: { state: "retryable", action: "edit", code: "C", message: "m" } }), { state: "retryable", action: "edit", code: "C", message: "m" });
  assert.deepEqual(lib.parseView(null), { state: "received" });
});
