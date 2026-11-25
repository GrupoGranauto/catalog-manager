// AI-DS-V1-MIGRATION-PHASE-3-FIX-3 — CATALOG-REACTIVATE-SHARED-STATE (`npm test`): «Reactivar catálogo» no puede repetirse entre el 2xx y la lista nueva, y la tarjeta y la tabla comparten
// progreso y error.
//
// Causa raíz de F2-R1: el turno se liberaba con la respuesta mientras la lista aún se recargaba; la instancia que actuó seguía deshabilitada, pero la hermana no.
//
// Evidencia: pruebas de comportamiento sobre el módulo REAL que usa el botón (`lib/catalogReactivationHold` + `lib/rowActionLock` + `lib/rowActionFeedback`), con peticiones simuladas y contador.
// «Montar/desmontar» se simula con el mismo registro que usan los componentes. Sin entorno DOM (no se agregan dependencias): el montaje real y la recarga retenida se verificaron en arnés local.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { loadTsx } from "./helpers/loadTsx.mjs";

const hold = await loadTsx("@/lib/catalogReactivationHold");
// El módulo importa el turno y el almacén sin sufijo de versión: se toman ESAS mismas instancias (`loadTsx` crea una copia nueva en cada llamada).
const compiled = (name) => import(new URL(`../node_modules/.cache/ui-tests/lib/${name}.mjs`, import.meta.url).href);
const { activeRowLockCount, catalogLockKey, isRowLocked, rowLockProgress, runWithRowLock } = await compiled("rowActionLock");
const { getRowActionFeedback } = await compiled("rowActionFeedback");

const source = (file) => readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");
const tick = () => new Promise((resolve) => setImmediate(resolve));
const errorOf = (id) => getRowActionFeedback(hold.reactivationFeedbackKey(id)).error;

// «Pantalla»: tarjeta y tabla montadas, petición POST simulada con contador y lecturas de lista pedidas (solo lectura).
function screen(id, { version = "v1" } = {}) {
  const posts = [];
  const reads = [];
  const unmounts = [hold.mountReactivationInstance(id), hold.mountReactivationInstance(id)];
  const click = () =>
    hold.runCatalogReactivation({
      catalogId: id,
      listVersion: version,
      send: () => new Promise((resolve) => posts.push(resolve)),
      onConfirmed: () => reads.push("GET"),
    });

  return {
    posts,
    reads,
    card: click,
    table: click,
    async removeRow() {
      unmounts.splice(0).forEach((unmount) => unmount());
      await tick();
    },
  };
}

const OK = { status: "confirmed" };
const failed = (message) => ({ status: "failed", message });

function assertClean() {
  assert.equal(activeRowLockCount(), 0, "sin turnos");
  assert.equal(hold.activeHoldCount(), 0, "sin retenciones");
}

test("C1 se conserva: tarjeta y tabla en el mismo tick, ambas sin estado previo → UNA petición", async () => {
  const ui = screen("c1");

  assert.equal(isRowLocked(catalogLockKey("c1")), false, "ambas habilitadas antes de la primera adquisición");

  const a = ui.table();
  const b = ui.card();

  assert.equal(ui.posts.length, 1);
  assert.equal(await b, "locked");
  ui.posts[0](failed("x"));
  await a;
  await ui.removeRow();
  assertClean();
});

test("F2-R1: tras el 2xx y con la lista retenida, ninguna variante puede repetir el POST; la fila que sale de la lista libera el turno", async () => {
  for (const [first, other] of [["table", "card"], ["card", "table"]]) {
    const ui = screen("c2");
    const run = ui[first]();

    assert.equal(ui.posts.length, 1);
    assert.equal(await ui[other](), "locked", "durante el POST");
    ui.posts[0](OK);
    assert.equal(await run, "confirmed");

    // Lista todavía sin actualizar: el turno sigue tomado y el estado es compartido.
    assert.deepEqual(ui.reads, ["GET"]);
    assert.equal(hold.isAwaitingList("c2"), true);
    assert.equal(isRowLocked(catalogLockKey("c2")), true);
    assert.equal(rowLockProgress(catalogLockKey("c2")), hold.REACTIVATING);
    assert.equal(await ui[other](), "locked", "durante la recarga, desde la otra variante");
    assert.equal(await ui[first](), "locked", "y desde la misma");
    assert.equal(ui.posts.length, 1, "POST realizados: 1");
    assert.equal(errorOf("c2"), null, "el éxito no se presenta como fallo");

    await ui.removeRow();                                          // la lista nueva ya no trae la fila
    assert.equal(hold.isAwaitingList("c2"), false);
    assertClean();
  }
});

test("lectura posterior fallida o lista sin cambios: sin segundo POST, sin error de reactivación, sin bloqueo permanente (la pantalla que se reemplaza libera) y sin reintentos", async () => {
  const ui = screen("c3");
  const run = ui.table();

  ui.posts[0](OK);
  await run;

  // La lectura falla o devuelve lo mismo: no hay evidencia → sigue retenido, aunque pasen ciclos.
  hold.confirmListVersion("c3", "v1");
  await tick();
  assert.equal(hold.isAwaitingList("c3"), true);
  assert.equal(await ui.card(), "locked");
  assert.equal(ui.posts.length, 1);
  assert.equal(errorOf("c3"), null);

  // Recuperación por lectura: la pantalla de error reemplaza la lista, o la lectura correcta ya no trae la fila → se desmontan las instancias.
  await ui.removeRow();
  assertClean();
});

test("operación legítima futura: no hay marca permanente (fila ausente y reaparece, o misma fila con una versión nueva)", async () => {
  const first = screen("c4");
  let run = first.table();

  first.posts[0](OK);
  await run;
  await first.removeRow();

  const later = screen("c4", { version: "v3" });                   // desactivado otra vez, más tarde
  run = later.card();
  assert.equal(later.posts.length, 1);
  later.posts[0](OK);
  await run;

  // Sin llegar a desmontarse: llega una lectura posterior en la que la fila sigue con otra versión.
  hold.confirmListVersion("c4", "v5");
  assert.equal(hold.isAwaitingList("c4"), false);
  assert.equal(isRowLocked(catalogLockKey("c4")), false);

  run = later.table();
  assert.equal(later.posts.length, 2);
  later.posts[1](failed("x"));
  await run;
  await later.removeRow();
  assertClean();
});

test("fallo confirmado: error compartido por catálogo, turno liberado; reintento manual desde la OTRA variante limpia el error → dos POST en total", async () => {
  const ui = screen("c5");
  let run = ui.table();

  ui.posts[0](failed("No se pudo reactivar el catálogo"));
  assert.equal(await run, "failed");
  assert.equal(errorOf("c5"), "No se pudo reactivar el catálogo");
  assert.equal(isRowLocked(catalogLockKey("c5")), false);
  assert.equal(ui.posts.length, 1, "sin reintento automático");
  assert.deepEqual(ui.reads, [], "un fallo no recarga");

  run = ui.card();
  assert.equal(errorOf("c5"), null);
  assert.equal(await ui.table(), "locked");
  ui.posts[1](OK);
  await run;
  assert.equal(ui.posts.length, 2);
  assert.equal(errorOf("c5"), null);
  await ui.removeRow();
  assertClean();
});

test("resultado incierto (error de red) conserva el comportamiento anterior; una excepción o un envío ignorado no dejan el turno tomado", async () => {
  const ui = screen("c6");
  const run = ui.table();

  ui.posts[0](failed("No se pudo conectar con el servidor. Revisa tu conexión e intenta de nuevo."));
  await run;
  assert.match(errorOf("c6"), /No se pudo conectar/);
  assert.equal(isRowLocked(catalogLockKey("c6")), false);

  const ignored = ui.card();
  ui.posts[1]({ status: "ignored" });
  assert.equal(await ignored, "ignored");
  assert.equal(hold.isAwaitingList("c6"), false);

  await assert.rejects(hold.runCatalogReactivation({ catalogId: "c6", listVersion: "v1", send: () => Promise.reject(new Error("boom")), onConfirmed: () => {} }));
  await ui.removeRow();
  assertClean();
});

test("desmontaje con el POST en vuelo: no libera el turno; la instancia nueva no envía; la respuesta tardía no deja retenciones ni avisos huérfanos", async () => {
  for (const result of [OK, failed("tarde")]) {
    const ui = screen("c7");
    const run = ui.table();

    await ui.removeRow();
    assert.equal(isRowLocked(catalogLockKey("c7")), true);

    const again = screen("c7");
    assert.equal(await again.card(), "locked");
    assert.equal(again.posts.length, 0);
    await again.removeRow();

    ui.posts[0](result);
    await run;
    assert.equal(errorOf("c7"), null);
    assertClean();
  }
});

test("remontaje dentro del mismo commit (baja y alta antes de la microtarea) no pierde la retención", async () => {
  const unmount = hold.mountReactivationInstance("c8");

  await hold.runCatalogReactivation({ catalogId: "c8", listVersion: "v1", send: async () => OK, onConfirmed: () => {} });
  unmount();
  const next = hold.mountReactivationInstance("c8");
  unmount();                                                       // baja repetida: sin efecto
  await tick();
  assert.equal(hold.isAwaitingList("c8"), true);
  next();
  await tick();
  assertClean();
});

test("aislamiento y propietario: otros catálogos siguen libres; las operaciones del MISMO catálogo quedan excluidas mientras se retiene; liberar uno no libera otro", async () => {
  const a = screen("c9");
  const b = screen("c10");
  const runA = a.table();
  const runB = b.table();

  assert.equal(a.posts.length + b.posts.length, 2);
  a.posts[0](OK);
  b.posts[0](OK);
  await Promise.all([runA, runB]);

  let called = 0;
  assert.equal(await runWithRowLock(catalogLockKey("c9"), null, async () => (called += 1)), false, "solicitar borrado del mismo catálogo espera");
  assert.equal(await runWithRowLock(catalogLockKey("c11"), null, async () => (called += 1)), true);
  assert.equal(called, 1);

  await a.removeRow();
  assert.equal(hold.isAwaitingList("c10"), true);
  assert.equal(isRowLocked(catalogLockKey("c10")), true);
  await b.removeRow();
  assertClean();
});

test("el botón usa ese módulo: registra sus instancias, confirma la versión, no ofrece reactivar mientras espera la lista y «Actualizar lista» solo lee", () => {
  const button = source("components/ReactivateCatalogButton.tsx");
  const page = source("app/organizations/[organizationId]/catalogs/inactive/page.tsx");

  assert.match(button, /useEffect\(\(\) => mountReactivationInstance\(catalogId\), \[catalogId\]\);/);
  assert.match(button, /confirmListVersion\(catalogId, listVersion\);/);
  assert.match(button, /useRowActionFeedback\(reactivationFeedbackKey\(catalogId\)\)/);

  const waiting = button.slice(button.indexOf("if (awaitingList) {"), button.lastIndexOf("  return ("));

  assert.match(waiting, /Catálogo reactivado\. Actualizando la lista/);
  assert.match(waiting, /onClick=\{refresh\}/);
  assert.doesNotMatch(waiting, /handleReactivate|authFetch|role="alert"/);
  assert.equal(page.split('listVersion={catalog.fecha_actualizacion ?? ""}').length - 1, 2, "tarjeta y tabla");
  assert.doesNotMatch(source("lib/catalogReactivationHold.ts"), /setTimeout|setInterval|localStorage|sessionStorage|authFetch|fetch\(/);
});
