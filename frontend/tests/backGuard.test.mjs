// Boton Atras/Adelante del navegador con la tabla pendiente (`npm test`): guarda de historial probada con un navegador simulado.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { FLOOR_MARK, GUARD_MARK, installBackGuard, isFloorEntry, isGuardEntry } from "../src/lib/backGuard.ts";
import { isInsideFieldsSection } from "../src/lib/tableSync.ts";

const ORIGIN = "https://app.example";
const O = "org1";
const C = "cat1";
const CATALOG = `/organizations/${O}/catalogs/${C}`;
const FIELDS = `${CATALOG}/fields`;

// Navegador simulado con la semantica del historial real: pushState descarta las entradas "adelante", back/forward mueven el indice y disparan popstate.
class Browser {
  constructor(paths, index = paths.length - 1) {
    this.entries = paths.map((path) => ({ url: ORIGIN + path, state: { __NA: true } }));
    this.index = index;
    this.listeners = new Set();

    const history = {
      pushState: (data, _unused, url) => {
        this.entries.splice(this.index + 1);
        this.entries.push({ url: url ?? this.entries[this.index].url, state: data });
        this.index += 1;
      },
      replaceState: (data, _unused, url) => {
        this.entries[this.index] = { url: url ?? this.entries[this.index].url, state: data };
      },
      back: () => this.go(-1),
      forward: () => this.go(1),
    };
    const location = {};

    Object.defineProperty(history, "state", { get: () => this.entries[this.index].state });
    Object.defineProperty(location, "href", { get: () => this.entries[this.index].url });
    Object.defineProperty(location, "pathname", { get: () => new URL(this.entries[this.index].url).pathname });

    this.env = {
      history,
      location,
      addEventListener: (_type, listener) => this.listeners.add(listener),
      removeEventListener: (_type, listener) => this.listeners.delete(listener),
    };
  }

  go(step) {
    const next = this.index + step;

    if (next < 0 || next >= this.entries.length) {
      return;
    }

    this.index = next;

    for (const listener of [...this.listeners]) {
      listener({ state: this.entries[this.index].state });
    }
  }

  // Un clic en un enlace interno (Link): empuja una entrada nueva.
  link(path) {
    this.env.history.pushState({ __NA: true }, "", ORIGIN + path);
  }

  get path() {
    return this.env.location.pathname;
  }
}

function setup(paths = ["/", CATALOG, FIELDS]) {
  const browser = new Browser(paths);
  const blocked = { count: 0 };
  const guard = installBackGuard(browser.env, {
    isInsideSection: (path) => isInsideFieldsSection(path, O, C),
    onBlocked: () => {
      blocked.count += 1;
    },
  });

  return { browser, blocked, guard };
}

// --- activacion ---------------------------------------------------------------------------------------------------------------------

test("al activarse deja un piso marcado y un centinela encima, ambos en la URL de Campos", () => {
  const { browser } = setup();

  assert.equal(browser.entries.length, 4);                       // [/, catalogo, piso, centinela]
  assert.equal(isFloorEntry(browser.entries[2].state), true);
  assert.equal(isGuardEntry(browser.entries[3].state), true);
  assert.equal(browser.index, 3);
  assert.equal(browser.path, FIELDS);
  assert.equal(browser.entries[2].state.__NA, true);             // conserva los datos internos de Next.js del piso
  assert.equal(browser.listeners.size, 1);
});

test("si ya se esta sobre un centinela (recarga) no se crea otro piso", () => {
  const { browser } = setup();
  const before = browser.entries.length;

  installBackGuard(browser.env, { isInsideSection: (path) => isInsideFieldsSection(path, O, C), onBlocked: () => {} });

  assert.equal(browser.entries.length, before);
});

// --- Atras ----------------------------------------------------------------------------------------------------------------------------

test("pending=true + Atras: se queda en Campos, se muestra el dialogo y el historial no crece", () => {
  const { browser, blocked } = setup();

  browser.go(-1);

  assert.equal(browser.path, FIELDS);                            // permanece en Campos
  assert.equal(blocked.count, 1);                                // dialogo visible
  assert.equal(browser.entries.length, 4);                       // sin crecimiento
  assert.equal(browser.index, 3);
  assert.equal(isGuardEntry(browser.entries[browser.index].state), true);
});

test("pulsar Atras muchas veces no crea un bucle ni hace crecer el historial", () => {
  const { browser, blocked } = setup();

  for (let i = 0; i < 25; i += 1) {
    browser.go(-1);
  }

  assert.equal(blocked.count, 25);
  assert.equal(browser.entries.length, 4);
  assert.equal(browser.index, 3);
  assert.equal(browser.path, FIELDS);
});

test("Adelante nunca puede sacar de Campos: tras el bloqueo no hay entradas adelante", () => {
  const { browser, blocked } = setup();

  browser.go(-1);
  browser.go(1);

  assert.equal(browser.path, FIELDS);
  assert.equal(browser.index, browser.entries.length - 1);
  assert.equal(blocked.count, 1);                                // Adelante no cuenta como intento de salir
});

test("navegacion legitima dentro de Campos: de /fields/new a /fields con Atras no se bloquea", () => {
  const { browser, blocked } = setup();

  browser.link(`${FIELDS}/new`);                                 // el usuario entra a Nuevo campo desde un enlace
  browser.go(-1);                                                // Atras: cae en el centinela de /fields

  assert.equal(browser.path, FIELDS);
  assert.equal(blocked.count, 0);

  browser.go(1);                                                 // Adelante: vuelve a /fields/new
  assert.equal(browser.path, `${FIELDS}/new`);
  assert.equal(blocked.count, 0);

  browser.go(-1);
  browser.go(-1);                                                // un segundo Atras desde el centinela SI intenta salir
  assert.equal(blocked.count, 1);
  assert.equal(browser.path, FIELDS);
});

test("un salto multiple que aterriza fuera de Campos se revierte con forward y se bloquea", () => {
  const { browser, blocked } = setup();

  browser.go(-3);                                                // menu de historial: salta hasta "/"

  assert.equal(browser.path, FIELDS);
  assert.equal(blocked.count >= 1, true);
  assert.equal(isGuardEntry(browser.entries[browser.index].state), true);
  assert.equal(browser.entries.length, 4);
});

// --- desbloqueo -----------------------------------------------------------------------------------------------------------------------

test("al sincronizarse (pending=false) se retiran los oyentes y se baja del centinela", () => {
  const { browser, guard } = setup();

  guard.dispose();

  assert.equal(browser.listeners.size, 0);
  assert.equal(browser.index, 2);                                // en el piso: la misma URL, historial como antes de la guarda
  assert.equal(browser.path, FIELDS);
});

test("pending=false: Atras vuelve a ser normal desde la primera pulsacion", () => {
  const { browser, blocked, guard } = setup();

  guard.dispose();
  browser.go(-1);                                                // sale hacia la pagina anterior sin ningun bloqueo

  assert.equal(browser.path, CATALOG);
  assert.equal(blocked.count, 0);
});

test("sin guarda (nunca hubo pendiente) el navegador se comporta con normalidad", () => {
  const browser = new Browser(["/", CATALOG, FIELDS]);

  assert.equal(browser.listeners.size, 0);

  browser.go(-1);
  assert.equal(browser.path, CATALOG);
  assert.equal(browser.entries.length, 3);                       // nada se agrego
});

test("dispose es idempotente y no hace Atras dos veces", () => {
  const { browser, guard } = setup();

  guard.dispose();
  guard.dispose();

  assert.equal(browser.index, 2);
});

test("si se sale de la pagina antes de sincronizar, dispose no mueve el historial (no esta sobre el centinela)", () => {
  const { browser, guard } = setup();

  browser.link("/accesos");                                      // navegacion programatica fuera de Campos
  const index = browser.index;
  guard.dispose();

  assert.equal(browser.index, index);
  assert.equal(browser.path, "/accesos");
});

test("activar, desactivar y volver a activar no acumula entradas", () => {
  const { browser, guard } = setup();

  guard.dispose();

  for (let i = 0; i < 5; i += 1) {
    const next = installBackGuard(browser.env, { isInsideSection: (path) => isInsideFieldsSection(path, O, C), onBlocked: () => {} });

    next.dispose();
  }

  assert.ok(browser.entries.length <= 4, String(browser.entries.length));
  assert.equal(browser.path, FIELDS);
  assert.equal(browser.listeners.size, 0);
});

test("los marcadores tienen nombres propios para no chocar con los datos de Next.js", () => {
  assert.notEqual(GUARD_MARK, FLOOR_MARK);
  assert.match(GUARD_MARK, /^__/);
});

// --- el componente ---------------------------------------------------------------------------------------------------------------

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

test("la guarda del historial solo se registra mientras haya estructura pendiente y se retira al sincronizar", () => {
  const code = source("components/TableSyncGuard.tsx");

  assert.match(code, /if \(!pending\) \{\s*return;\s*\}\s*const guard = installBackGuard\(window, \{/);
  assert.match(code, /onBlocked: \(\) => setBlockedOpen\(true\)/);
  assert.match(code, /return guard\.dispose;/);
  assert.match(code, /\[pending, organizationId, catalogId\]/);
});

test("Cancelar en nuevo/editar campo navega a la lista de Campos con una ruta (no con history.back)", () => {
  for (const path of ["components/NewCatalogFieldForm.tsx", "components/EditCatalogFieldForm.tsx"]) {
    const code = source(path);

    assert.doesNotMatch(code, /router\.back\(\)/, path);
    // Directo, o con la ruta de Campos en una constante `fieldsPath` (la edicion la reutiliza al guardar y al cancelar).
    assert.match(
      code,
      /router\.push\(`\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalogId\}\/fields`\)|const fieldsPath = `\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalogId\}\/fields`;[\s\S]*onClick=\{\(\) => unsaved\.request\(\(\) => router\.push\(fieldsPath\)\)\}/,
      path,
    );
  }
});

test("ningun componente de la seccion Campos navega con router.push/replace fuera de Campos", () => {
  for (const path of ["components/NewCatalogFieldForm.tsx", "components/EditCatalogFieldForm.tsx", "components/DeleteCatalogFieldButton.tsx", "components/CreateTableButton.tsx",
                      "components/TableSyncGuard.tsx"]) {
    const code = source(path);

    for (const match of code.matchAll(/router\.(push|replace)\(\s*(`[^`]*`|"[^"]*")/g)) {
      // Unica excepcion: tras CANCELAR la creacion de un catalogo (ya no existe) la guarda sale a la lista de catalogos de la organizacion.
      const cancelExit = path === "components/TableSyncGuard.tsx" && match[2] === "`/organizations/${organizationId}`";

      assert.ok(cancelExit || /\/fields`$/.test(match[2]), `${path}: ${match[0]}`);
    }
  }
});