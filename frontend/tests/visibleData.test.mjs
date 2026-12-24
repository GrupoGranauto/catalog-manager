// OPS-04: con filtro o pagina 2+, ninguna accion de fila se libera ni se vuelve a ofrecer hasta que las filas visibles son las nuevas. Comportamiento del modulo real y guardas de su uso.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { mock, test } from "node:test";

import { loadTsx } from "./helpers/loadTsx.mjs";

const { isVisibleDataStale, markVisibleDataFailed, markVisibleDataFresh, markVisibleDataPending, whenVisibleDataSettled, settledWithin, RELOAD_TIMEOUT_MS } = await loadTsx("@/lib/visibleData");

const source = (file) => readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

const tick = () => new Promise((resolve) => setImmediate(resolve));

function watch(catalogId) {
  const state = { done: false };
  whenVisibleDataSettled(catalogId).then(() => (state.done = true));

  return state;
}

test("sin lectura pendiente no se espera", async () => {
  const wait = watch("a");
  await tick();
  assert.equal(wait.done, true);
  assert.equal(isVisibleDataStale("a"), false);
});

test("la espera dura hasta que llegan las filas nuevas y solo afecta a su catalogo", async () => {
  markVisibleDataPending("b");
  const wait = watch("b");
  const other = watch("c");
  await tick();
  assert.deepEqual([wait.done, other.done, isVisibleDataStale("b")], [false, true, true]);
  markVisibleDataPending("b");                                        // una segunda lectura del servidor no pierde a quien espera
  markVisibleDataFresh("b");
  await tick();
  assert.deepEqual([wait.done, isVisibleDataStale("b")], [true, false]);
});

test("si la lectura falla termina la espera pero las filas siguen atrasadas hasta una lectura correcta", async () => {
  markVisibleDataPending("d");
  const wait = watch("d");
  markVisibleDataFailed("d");
  await tick();
  assert.deepEqual([wait.done, isVisibleDataStale("d")], [true, true]);
  markVisibleDataFresh("d");
  assert.equal(isVisibleDataStale("d"), false);
});

test("la espera es acotada: sin respuesta termina en false y una respuesta tardia no cambia el resultado", async () => {
  mock.timers.enable({ apis: ["setTimeout"] });

  try {
    let answer;
    const results = [];
    settledWithin(new Promise((resolve) => (answer = resolve))).then((value) => results.push(value));
    mock.timers.tick(RELOAD_TIMEOUT_MS - 1);
    await Promise.resolve();
    assert.deepEqual(results, []);
    mock.timers.tick(1);
    await Promise.resolve();
    assert.deepEqual(results, [false]);
    answer();
    await Promise.resolve();
    assert.deepEqual(results, [false]);
    assert.equal(await settledWithin(Promise.resolve()), true);
    assert.equal(await settledWithin(Promise.reject(new Error("demo"))), true);
  } finally {
    mock.timers.reset();
  }
});

test("la tabla publica el estado y las tres acciones de fila lo esperan dentro de su turno", () => {
  const table = source("components/RecordsTable.tsx");

  assert.match(table, /markVisibleDataPending\(catalogId\);\s+setRefreshToken/);
  assert.match(table, /if \(!\(await refreshFromServer\(\)\)\) \{\s+usingInitial\.current = false;\s+readAgain\(\);/, "sin respuesta del servidor, la tabla lee sus filas por su cuenta");
  assert.match(table, /const deadline = isVisibleDataStale\(catalogId\)\s+\? setTimeout/);
  assert.match(table, /if \(finished\) \{\s+return;/, "una respuesta posterior al limite no cuenta");
  assert.match(table, /if \(startedAt !== generation\.current\) \{\s+return;/);
  assert.match(table, /if \(startedAt === generation\.current\) \{\s+markVisibleDataFresh\(catalogId\);/, "una peticion anterior al cambio no da las filas por nuevas");
  assert.match(table, /!retried\.current\) \{\s+retried\.current = true;/);
  assert.match(table, /markVisibleDataFailed\(catalogId\);/);

  assert.match(table, /const refreshFromServer = useRefreshAndWait\(\);/, "la espera es de la tabla: una fila desmontada no suelta el turno");
  assert.equal((table.match(/refreshAndWait=\{refreshAndWait\}/g) ?? []).length, 4);

  for (const file of ["components/DeleteRecordButton.tsx", "components/RecordStatusButton.tsx", "components/VendorStatusToggle.tsx"]) {
    const code = source(file);

    assert.match(code, /await refreshAndWait\(\);\s+await whenVisibleDataSettled\(catalogId\);/, file);
    assert.doesNotMatch(code, /useRefreshAndWait/, file);
    assert.match(code, /useVisibleDataStale\(catalogId\)/, file);
  }
});
