// AI-DS-V1-MIGRATION-PHASE-3-FIX-2 — SYNCHRONOUS-ROW-ACTION-GUARD (`npm test`): las variantes tarjeta y tabla no pueden enviar a la vez dos peticiones mutantes de la misma operación.
//
// Causa raíz de C1: el bloqueo entre variantes dependía del estado de React (render → efecto → publicación → `disabled`); dos activaciones en el mismo tick iniciaban dos peticiones.
// Corrección: `lib/rowActionLock` toma el turno por entidad de forma SÍNCRONA antes de la petición y lo libera al terminar.
//
// Evidencia: pruebas de comportamiento sobre el módulo REAL que usan los componentes (`runWithRowLock`), con peticiones simuladas y contador; más guardas de que cada manejador mutante pasa por él.
// LIMITACIÓN: sin entorno DOM en el repositorio (no se agregan dependencias): el montaje real de los componentes con dos variantes se verificó en un arnés local temporal.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { loadTsx } from "./helpers/loadTsx.mjs";

const {
  activeRowLockCount,
  catalogLockKey,
  fieldLockKey,
  isRowLocked,
  recordLockKey,
  rowLockProgress,
  runWithRowLock,
  tryAcquireRowLock,
} = await loadTsx("@/lib/rowActionLock");

const source = (file) => readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

// Petición simulada que queda pendiente hasta que la prueba la resuelve; cuenta cada llamada real.
function fakeApi() {
  const calls = [];

  return {
    calls,
    request(name) {
      let resolve;
      let reject;
      const promise = new Promise((ok, fail) => {
        resolve = ok;
        reject = fail;
      });

      calls.push({ name, resolve, reject });

      return promise;
    },
  };
}

// Una «instancia» (tarjeta o tabla): lo mismo que hace cada componente, `runWithRowLock(clave, progreso, enviar)`.
const instance = (api, key, name, progress = null) => () => runWithRowLock(key, progress, () => api.request(name));

test("adquisición síncrona: el turno existe en el mismo tick, antes de cualquier petición, render o efecto", () => {
  const release = tryAcquireRowLock("k-sync");

  assert.equal(typeof release, "function");
  assert.equal(isRowLocked("k-sync"), true);
  assert.equal(tryAcquireRowLock("k-sync"), null, "el segundo intento del mismo tick queda bloqueado de inmediato");

  release();
  assert.equal(isRowLocked("k-sync"), false);
});

test("C1: tarjeta y tabla activadas en el mismo tick → UNA petición; reintentos desde ambas siguen en UNA; al resolver se libera", async () => {
  const api = fakeApi();
  const key = recordLockKey("cat-1", "reg-1");
  const card = instance(api, key, "PUT");
  const table = instance(api, key, "PUT");

  const first = card();
  const second = table();                                   // mismo tick, sin ningún await entre ambas

  assert.equal(api.calls.length, 1);
  assert.equal(await second, false);

  assert.equal(await card(), false);
  assert.equal(await table(), false);
  assert.equal(api.calls.length, 1, "contador real de peticiones: 1");

  api.calls[0].resolve();
  assert.equal(await first, true);
  assert.equal(isRowLocked(key), false);
  assert.equal(activeRowLockCount(), 0);
});

test("Rechazar: doble activación → 1 petición; falla, se libera, reintento manual → 1 petición más y éxito (sin reintentos automáticos)", async () => {
  const api = fakeApi();
  const key = catalogLockKey("cat-9");
  const reject = instance(api, key, "DELETE deletion-request", "Rechazando...");
  const errors = [];
  // Como el componente: la petición falla dentro de la tarea y el mensaje se guarda (no se propaga).
  const guarded = () => runWithRowLock(key, "Rechazando...", () => api.request("DELETE").catch((error) => errors.push(error.message)));

  const a = guarded();
  const b = reject();

  assert.equal(api.calls.length, 1);
  assert.equal(rowLockProgress(key), "Rechazando...");
  await b;

  api.calls[0].reject(new Error("No se pudo rechazar la solicitud"));
  await a;

  assert.deepEqual(errors, ["No se pudo rechazar la solicitud"]);
  assert.equal(isRowLocked(key), false);
  assert.equal(api.calls.length, 1, "no hay reintento automático");

  const retry = guarded();
  const concurrent = reject();

  assert.equal(api.calls.length, 2, "una sola petición por intento autorizado");
  api.calls[1].resolve();
  assert.equal(await retry, true);
  assert.equal(await concurrent, false);
  assert.equal(activeRowLockCount(), 0);
});

test("Reactivar: dos activaciones simultáneas generan una sola petición (la idempotencia del PUT no sustituye la protección)", async () => {
  const api = fakeApi();
  const key = recordLockKey("cat-1", "reg-2");
  const runs = [instance(api, key, "PUT", "Reactivando...")(), instance(api, key, "PUT", "Reactivando...")()];

  assert.equal(api.calls.length, 1);
  api.calls[0].resolve();
  assert.deepEqual(await Promise.all(runs), [true, false]);
  assert.equal(activeRowLockCount(), 0);
});

test("acciones incompatibles: Aprobar y Rechazar la misma solicitud comparten el turno del catálogo; solo la primera envía", async () => {
  for (const order of [["approve", "reject"], ["reject", "approve"]]) {
    const api = fakeApi();
    const runs = order.map((name) => instance(api, catalogLockKey("cat-7"), name)());

    assert.deepEqual(api.calls.map((call) => call.name), [order[0]]);
    api.calls[0].resolve();
    assert.deepEqual(await Promise.all(runs), [true, false]);
  }

  // Dar de baja/reactivar y eliminar un registro también son incompatibles.
  const api = fakeApi();
  const key = recordLockKey("cat-7", "reg-1");
  const runs = [instance(api, key, "PUT")(), instance(api, key, "DELETE")()];

  assert.equal(api.calls.length, 1);
  api.calls[0].resolve();
  await Promise.all(runs);
});

test("entidades independientes: otros registros, catálogos y campos se ejecutan a la vez (no hay turno global) y las claves no colisionan", async () => {
  const keys = [
    recordLockKey("cat-1", "reg-1"),
    recordLockKey("cat-1", "reg-2"),
    recordLockKey("cat-2", "reg-1"),                   // mismo id de registro en otro catálogo
    fieldLockKey("cat-1", "reg-1"),                    // mismo id, otro tipo de entidad
    catalogLockKey("cat-1"),
    catalogLockKey("cat-2"),
  ];

  assert.equal(new Set(keys).size, keys.length);

  const api = fakeApi();
  const runs = keys.map((key) => instance(api, key, key)());

  assert.equal(api.calls.length, keys.length);
  assert.equal(activeRowLockCount(), keys.length);
  api.calls.forEach((call) => call.resolve());
  await Promise.all(runs);
  assert.equal(activeRowLockCount(), 0);
});

test("desmontaje: el turno no depende de la instancia; una instancia nueva de la misma entidad lo reconoce y no envía hasta que termina la original", async () => {
  const api = fakeApi();
  const key = recordLockKey("cat-1", "reg-3");
  const original = instance(api, key, "PUT", "Reactivando...")();

  // La fila se desmonta (nada que llamar: no existe ninguna liberación ligada al ciclo de vida) y se monta otra instancia.
  const remounted = instance(api, key, "PUT", "Reactivando...");

  assert.equal(isRowLocked(key), true);
  assert.equal(rowLockProgress(key), "Reactivando...");
  assert.equal(await remounted(), false);
  assert.equal(api.calls.length, 1);

  api.calls[0].resolve();                                  // respuesta tardía
  await original;
  assert.equal(isRowLocked(key), false);

  const next = remounted();

  assert.equal(api.calls.length, 2);
  api.calls[1].resolve();
  await next;
});

test("propietario: liberación repetida, de un turno anterior o inexistente no libera el turno de una operación posterior", () => {
  const first = tryAcquireRowLock("k-owner");

  first();
  first();                                                 // repetida: sin efecto

  const second = tryAcquireRowLock("k-owner");

  first();                                                 // propietario anterior (respuesta tardía)
  assert.equal(isRowLocked("k-owner"), true, "el turno posterior sigue tomado");

  second();
  assert.equal(isRowLocked("k-owner"), false);
  second();                                                // turno inexistente
  assert.equal(activeRowLockCount(), 0);
});

test("excepciones: excepción síncrona, rechazo de promesa, error de red y error HTTP liberan el turno y se propagan sin reintentar", async () => {
  const failures = [
    () => {
      throw new Error("excepción síncrona");
    },
    () => Promise.reject(new Error("promesa rechazada")),
    async () => {
      await Promise.resolve();
      throw new TypeError("Failed to fetch");
    },
    async () => {
      const response = new Response("{}", { status: 500 });

      if (!response.ok) {
        throw new Error("HTTP 500");
      }
    },
  ];

  for (const task of failures) {
    let attempts = 0;

    await assert.rejects(runWithRowLock("k-errors", null, () => {
      attempts += 1;

      return task();
    }));

    assert.equal(attempts, 1);
    assert.equal(isRowLocked("k-errors"), false);
  }

  assert.equal(activeRowLockCount(), 0);
});

test("limpieza: tras muchas operaciones no queda ningún turno (sin crecimiento) y el módulo no usa temporizadores ni persistencia", async () => {
  for (let i = 0; i < 200; i += 1) {
    await runWithRowLock(recordLockKey("cat-1", `reg-${i}`), null, async () => {});
  }

  assert.equal(activeRowLockCount(), 0);
  assert.doesNotMatch(source("lib/rowActionLock.ts"), /setTimeout|setInterval|localStorage|sessionStorage|useEffect|fetch\(/);
});

test("cada manejador mutante duplicable pasa por el turno ANTES de la petición, con la clave de su entidad", () => {
  const routes = [
    ["components/DeletionRequestControls.tsx", /async function handleRequest\(\) \{\n    await runWithRowLock\(catalogLockKey\(catalogId\), null, sendRequest\);/],
    ["components/DeletionRequestControls.tsx", /await runWithRowLock\(catalogLockKey\(catalogId\), null, \(\) => sendApproval\(deletePhysicalTable, acknowledgeMissingTable\)\);/],
    ["components/DeletionRequestControls.tsx", /async function handleReject\(\) \{\n    await runWithRowLock\(catalogLockKey\(catalogId\), LABEL_REJECTING, sendRejection\);/],
    ["components/VendorStatusToggle.tsx", /await runWithRowLock\(recordLockKey\(catalogId, registroId\), payload\.ESTATUS \? "Reactivando\.\.\." : null, \(\) => sendStatus\(payload\)\);/],
    ["components/DeleteRecordButton.tsx", /async function handleDelete\(\) \{\n    await runWithRowLock\(recordLockKey\(catalogId, registroId\), null, sendDeletion\);/],
    ["components/DeleteCatalogFieldButton.tsx", /async function handleDelete\(\) \{\n    await runWithRowLock\(fieldLockKey\(catalogId, campoId\), null, sendDeletion\);/],
    ["components/DeactivateCatalogButton.tsx", /async function handleDeactivate\(\) \{\n    await runWithRowLock\(catalogLockKey\(catalogId\), null, sendDeactivation\);/],
    ["components/ReactivateCatalogButton.tsx", /async function handleReactivate\(\) \{\n    await runCatalogReactivation\(\{ catalogId, listVersion, send: sendReactivation, onConfirmed: refresh \}\);/],
    ["lib/catalogReactivationHold.ts", /const release = tryAcquireRowLock\(catalogLockKey\(catalogId\), REACTIVATING\);/],
  ];

  for (const [file, pattern] of routes) {
    assert.match(source(file), pattern, file);
  }

  // Las funciones que envían solo se llaman a través del turno.
  for (const [file, names] of [
    ["components/DeletionRequestControls.tsx", ["sendRequest", "sendApproval", "sendRejection"]],
    ["components/VendorStatusToggle.tsx", ["sendStatus"]],
    ["components/DeleteRecordButton.tsx", ["sendDeletion"]],
    ["components/DeleteCatalogFieldButton.tsx", ["sendDeletion"]],
    ["components/DeactivateCatalogButton.tsx", ["sendDeactivation"]],
    ["components/ReactivateCatalogButton.tsx", ["sendReactivation"]],
  ]) {
    const code = source(file);

    for (const name of names) {
      assert.equal(code.split(new RegExp(`\\b${name}\\b`)).length - 1, 2, `${file}: ${name} solo se define y se pasa al turno`);
    }
  }
});

test("las guardas anteriores se conservan y el estado visual refleja el turno (menú, botón de reactivar catálogo)", () => {
  for (const file of ["components/DeletionRequestControls.tsx", "components/DeleteRecordButton.tsx", "components/DeactivateCatalogButton.tsx", "components/ReactivateCatalogButton.tsx"]) {
    assert.match(source(file), /useGuardedAction\(\)/, file);
    assert.match(source(file), /useRowLocked\(/, file);
  }

  assert.match(source("components/VendorStatusToggle.tsx"), /if \(!submitGuard\.tryStart\(\)\)/);
  assert.match(source("components/DeleteCatalogFieldButton.tsx"), /if \(busy\.current\)/);
  assert.match(source("components/DeleteRecordButton.tsx"), /disabled=\{working \|\| locked\}/);
  assert.match(source("components/DeactivateCatalogButton.tsx"), /disabled=\{working \|\| locked\}/);
  assert.match(source("components/DeleteCatalogFieldButton.tsx"), /disabled=\{deleting \|\| locked\}/);
  assert.match(source("components/ReactivateCatalogButton.tsx"), /loading=\{working \|\| reactivating\}\n        disabled=\{locked\}/);
});

test("RecordsTable: una fila sin registro_id real no ofrece acciones mutantes del menú y no se inventa un identificador", () => {
  const table = source("components/RecordsTable.tsx");

  assert.match(table, /const hasIdentity = typeof record\["registro_id"\] === "string" && record\["registro_id"\]\.trim\(\) !== "";/);
  assert.match(table, /<tr key=\{hasIdentity \? registroId : index\}/);
  assert.match(table, /\{hasIdentity && !inactive && \(\(showEdit && hasEstadoFields\) \|\| showDelete\) && \(\n\s*<RowActionsMenu/);
  assert.doesNotMatch(table, /randomUUID|Math\.random/);
});
