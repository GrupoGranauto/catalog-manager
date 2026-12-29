// Cola de aprobaciones de borrado: una peticion a la vez, la fila marcada mientras tanto y un fallo no detiene a las siguientes.
import assert from "node:assert/strict";
import { test } from "node:test";

import { loadTsx } from "./helpers/loadTsx.mjs";

const { DELETING_LABEL, deletionKey, enqueueDeletion, releaseDeletion } = await loadTsx("@/lib/deletionQueue");
// Sin consulta `?v=`: es la MISMA instancia que importa la cola.
const { getRowActionFeedback } = await import("../node_modules/.cache/ui-tests/lib/rowActionFeedback.mjs");

const tick = () => new Promise((resolve) => setImmediate(resolve));

function gate() {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => {
    resolve = yes;
    reject = no;
  });

  return { promise, resolve, reject };
}

test("marca las dos filas al momento, pero envia la segunda solo cuando termina la primera (aunque falle)", async () => {
  const first = gate();
  const started = [];
  const a = deletionKey("catalog", "a");
  const b = deletionKey("user", "b");

  const one = enqueueDeletion(a, () => {
    started.push("a");

    return first.promise;
  });
  const two = enqueueDeletion(b, async () => {
    started.push("b");

    return "ok";
  });

  assert.equal(getRowActionFeedback(a).pending, DELETING_LABEL);
  assert.equal(getRowActionFeedback(b).pending, DELETING_LABEL);

  await tick();
  assert.deepEqual(started, ["a"]);

  first.reject(new Error("fallo"));
  await assert.rejects(one, /fallo/);
  assert.equal(await two, "ok");
  assert.deepEqual(started, ["a", "b"]);

  releaseDeletion(a, "fallo");
  releaseDeletion(b);
  assert.deepEqual(getRowActionFeedback(a), { pending: null, error: "fallo" });
  assert.deepEqual(getRowActionFeedback(b), { pending: null, error: null });
});

test("mientras hay borrados en curso se pregunta antes de salir; al terminar todos, ya no", async () => {
  const calls = [];
  globalThis.window = { addEventListener: (name) => calls.push(`add:${name}`), removeEventListener: (name) => calls.push(`remove:${name}`) };

  try {
    const first = gate();
    const one = enqueueDeletion(deletionKey("catalog", "c"), () => first.promise);
    const two = enqueueDeletion(deletionKey("catalog", "d"), async () => "ok");

    assert.deepEqual(calls, ["add:beforeunload"]);
    first.resolve("ok");
    await one;
    await two;
    await tick();
    assert.deepEqual(calls, ["add:beforeunload", "remove:beforeunload"]);
  } finally {
    delete globalThis.window;
  }
});
