// Salida tras guardar (useUnsavedChanges.leave): armar la guarda escribe en el historial y el enrutador cancela la navegacion que aun no llega, asi que la proteccion nunca vuelve por tiempo.
// Sin DOM ni navegador: el hook real se transpila y corre con hooks minimos de React, un historial y un documento simulados.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import ts from "typescript";

import { loadTsx } from "./helpers/loadTsx.mjs";

const SRC = fileURLToPath(new URL("../src/", import.meta.url));
const OUT = fileURLToPath(new URL("../node_modules/.cache/ui-tests/unsaved-rearm/", import.meta.url));

const REACT = `
  const h = () => globalThis.__hooks;
  const changed = (before, after) => !before || after.some((value, index) => !Object.is(value, before[index]));
  export function useState(initial) {
    const store = h(); const index = store.cursor++;
    if (!(index in store.slots)) store.slots[index] = typeof initial === "function" ? initial() : initial;
    return [store.slots[index], (next) => {
      const value = typeof next === "function" ? next(store.slots[index]) : next;
      if (!Object.is(value, store.slots[index])) { store.slots[index] = value; store.schedule(); }
    }];
  }
  export function useRef(initial) { return useState(() => ({ current: initial }))[0]; }
  export function useCallback(callback, deps) {
    const [memo] = useState(() => ({}));
    if (changed(memo.deps, deps)) { memo.deps = deps; memo.callback = callback; }
    return memo.callback;
  }
  export function useEffect(effect, deps) {
    const [memo] = useState(() => ({}));
    if (changed(memo.deps, deps)) { memo.deps = deps; h().pending.push([memo, effect]); }
  }
`;

async function compileHook() {
  for (const specifier of ["@/lib/backGuard", "@/lib/tableSync", "@/lib/unsavedChanges"]) {
    await loadTsx(specifier);
  }

  const { outputText } = ts.transpileModule(readFileSync(path.join(SRC, "lib/useUnsavedChanges.ts"), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });
  const code = outputText.replace(/(from\s+["'])([^"']+)(["'])/g, (_all, open, specifier, close) =>
    specifier === "react" ? `${open}./react.mjs${close}` : `${open}../lib/${specifier.slice("@/lib/".length)}.mjs${close}`,
  );

  mkdirSync(OUT, { recursive: true });
  writeFileSync(path.join(OUT, "react.mjs"), REACT);
  writeFileSync(path.join(OUT, "useUnsavedChanges.mjs"), code);

  return (await import(pathToFileURL(path.join(OUT, "useUnsavedChanges.mjs")).href)).useUnsavedChanges;
}

const hook = await compileHook();

function mount(t, props) {
  t.mock.timers.enable({ apis: ["setTimeout"] });

  const events = new EventTarget();
  const written = [];
  // Historial minimo: retroceder cambia la entrada actual y avisa con popstate, como el navegador.
  const entries = [null];
  let current = 0;
  const history = {
    get state() { return entries[current]; },
    pushState(state) { written.push("push"); entries.splice(current + 1, entries.length, state); current += 1; },
    replaceState(state) { entries[current] = state; },
    back() {
      if (current === 0) return;
      current -= 1;
      events.dispatchEvent(Object.assign(new Event("popstate"), { state: entries[current] }));
    },
    forward() {},
  };
  const document = new EventTarget();
  const location = { href: "http://app.test/form", pathname: "/form", origin: "http://app.test", search: "" };

  globalThis.document = document;
  globalThis.window = Object.assign(events, { history, location, setTimeout: (...args) => setTimeout(...args) });

  const store = { slots: [], cursor: 0, pending: [], cleanups: new Map(), api: null, props };
  let rendering = false;
  let again = false;

  const render = () => {
    if (rendering) { again = true; return; }
    rendering = true;
    do {
      again = false;
      store.cursor = 0;
      store.api = hook(store.props);
      for (const [memo, effect] of store.pending.splice(0)) {
        store.cleanups.get(memo)?.();
        store.cleanups.set(memo, effect());
      }
    } while (again);
    rendering = false;
  };

  store.schedule = render;
  globalThis.__hooks = store;
  render();

  t.after(() => { delete globalThis.__hooks; delete globalThis.window; delete globalThis.document; });

  return {
    written,
    update(next) { store.props = next; render(); },
    // Guarda y sale: la navegacion queda pendiente (la pantalla sigue montada).
    leave(action) { store.api.leave(action); t.mock.timers.tick(400); },
    type() { document.dispatchEvent(new Event("input")); },
    unmount() { for (const cleanup of store.cleanups.values()) cleanup?.(); },
  };
}

test("tras salir, la proteccion no vuelve por tiempo aunque la pantalla destino tarde", (t) => {
  const form = mount(t, { dirty: true, busy: true });
  let navigated = 0;

  form.leave(() => (navigated += 1));
  const writes = form.written.length;
  t.mock.timers.tick(60_000);

  assert.equal(navigated, 1);
  assert.equal(form.written.length, writes);
});

test("si la pantalla sigue abierta, la proteccion vuelve al capturar de nuevo", (t) => {
  const form = mount(t, { dirty: true, busy: false });

  form.leave(() => {});
  const writes = form.written.length;
  form.type();

  assert.equal(form.written.length, writes + 1);
});

test("tambien vuelve al empezar otro guardado", (t) => {
  const form = mount(t, { dirty: true, busy: false });

  form.leave(() => {});
  const writes = form.written.length;
  form.update({ dirty: true, busy: true });

  assert.equal(form.written.length, writes + 1);
});

test("con la pantalla ya cerrada, capturar en otra no escribe en el historial", (t) => {
  const form = mount(t, { dirty: true, busy: true });

  form.leave(() => {});
  form.unmount();
  const writes = form.written.length;
  form.type();

  assert.equal(form.written.length, writes);
});
