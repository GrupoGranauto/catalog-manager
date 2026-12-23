// Arnes de pruebas: ejecuta el `handleSubmit` REAL de DynamicRecordForm en node, sin DOM ni dependencias nuevas.
//
// El componente se transpila y se le sustituyen `react` (hooks minimos), el router y `authFetch` (red simulada: nada sale del proceso). El envio lee el arbol de elementos y arma el
// FormData como lo haria el navegador: la sanitizacion de `datetime-local` y de `text` replica lo comprobado en Chromium (un valor con zona horaria o con mas de 3 decimales queda VACIO).
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import ts from "typescript";

import { loadTsx } from "./loadTsx.mjs";

const SRC = fileURLToPath(new URL("../../src/", import.meta.url));
const OUT = fileURLToPath(new URL("../../node_modules/.cache/ui-tests/harness/", import.meta.url));

export function sanitizeDateTimeLocal(value) {
  const match = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?$/.exec(value);

  if (!match) {
    return "";
  }

  const [, day, hours, minutes, seconds = "00", fraction = ""] = match;
  const millis = fraction.replace(/0+$/, "");

  return `${day}T${hours}:${minutes}${seconds !== "00" || millis ? `:${seconds}` : ""}${millis ? `.${millis}` : ""}`;
}

const SHIMS = {
  react: `
    const h = () => globalThis.__formHarness;
    export function useState(initial) {
      const store = h(); const index = store.cursor++;
      if (!(index in store.slots)) store.slots[index] = typeof initial === "function" ? initial() : initial;
      return [store.slots[index], (next) => { store.slots[index] = typeof next === "function" ? next(store.slots[index]) : next; }];
    }
    export function useRef(initial) { return useState(() => ({ current: initial }))[0]; }
    export function useLayoutEffect() {}
    export function useEffect(effect) { h().effects[h().effectCursor++] = effect; }
  `,
  authContext: `export function useAuth() { return { appUser: globalThis.__formHarness.appUser }; }`,
  navigation: `export function useRouter() { return globalThis.__formHarness.router; }`,
  imageOperations: `export const sendImageCreate = (catalogId, key, replaces, data, file) => globalThis.__formHarness.fetch("/catalogs/" + catalogId + "/records/with-image", { method: "POST", headers: { "Idempotency-Key": key, ...(replaces ? { "Replaces-Key": replaces } : {}) }, body: JSON.stringify({ data, file: file && file.name }) }).then(async (r) => ({ status: r.status, body: await r.json().catch(() => null) }));
export const getImageOperation = async (catalogId, key) => { const r = await globalThis.__formHarness.fetch("/catalogs/" + catalogId + "/image-operations/" + key, {}); const b = await r.json().catch(() => null); const o = (b && b.operation) || {}; return o.state === "succeeded" ? { state: "succeeded", registroId: b.registro_id } : { state: o.state || "received", message: o.message }; };`,
  authFetch: `export function authFetch(url, init) { return globalThis.__formHarness.fetch(url, init ?? {}); }`,
  guard: `
    import { useState } from "./react.mjs";
    import { createActionGuard } from "../lib/asyncAction.mjs";
    export function useSubmitGuard() { return useState(createActionGuard)[0]; }
  `,
  // Sin DOM no hay cambios que detectar: salir y cerrar ejecutan la accion directamente (la logica real se prueba en unsavedChanges.test.mjs y en navegador).
  unsaved: `
    export const useFormDirty = () => ({ dirty: globalThis.__formHarness.formDirty === true, check() {} });
    export const useUnsavedChanges = (state) => { globalThis.__formHarness.unsaved = state; return { request: (action) => action(), leave: (action) => action(), dialog: {} }; };
  `,
};

const REPLACED = { react: "./react.mjs", "next/navigation": "./navigation.mjs", "@/lib/authFetch": "./authFetch.mjs", "@/services/imageOperations": "./imageOperations.mjs", "@/lib/useGuardedAction": "./guard.mjs", "@/lib/useUnsavedChanges": "./unsaved.mjs", "@/context/AuthContext": "./authContext.mjs" };

async function compileComponent() {
  mkdirSync(OUT, { recursive: true });

  for (const [name, code] of Object.entries(SHIMS)) {
    writeFileSync(path.join(OUT, `${name}.mjs`), code);
  }

  await loadTsx("@/lib/asyncAction");

  const { outputText } = ts.transpileModule(readFileSync(path.join(SRC, "components/DynamicRecordForm.tsx"), "utf8"), {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  });

  const dependencies = [...outputText.matchAll(/from\s+["'](@\/[^"']+)["']/g)].map((match) => match[1]);

  for (const specifier of dependencies) {
    if (!REPLACED[specifier]) {
      await loadTsx(specifier);
    }
  }

  const code = outputText.replace(/(from\s+["'])([^"']+)(["'])/g, (all, open, specifier, close) => {
    if (REPLACED[specifier]) {
      return `${open}${REPLACED[specifier]}${close}`;
    }

    return specifier.startsWith("@/") ? `${open}../${specifier.slice(2)}.mjs${close}` : all;
  });
  const target = path.join(OUT, `DynamicRecordForm.${process.pid}.mjs`);

  writeFileSync(target, code);

  return (await import(pathToFileURL(target).href)).default;
}

let component;

function walk(node, visit) {
  if (Array.isArray(node)) {
    node.forEach((child) => walk(child, visit));
  } else if (node && typeof node === "object" && node.props) {
    visit(node);
    walk(node.props.children, visit);
    walk(node.props.actions, visit);
  }
}

export const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
export const html = (status) => new Response("<html><body>Bad Gateway</body></html>", { status, headers: { "Content-Type": "text/html" } });

// `respond(call)` devuelve una Response o lanza (fallo de red). Cada llamada queda en `calls` como { method, url, body, headers, signal }.
// `environment` (opcional): usuario autenticado y localStorage simulados (alta con Idempotency-Key).
export async function mountRecordForm(props, respond, environment = {}) {
  component ??= await compileComponent();

  const store = { slots: [], cursor: 0, calls: [], navigations: [], files: {}, typed: {}, effects: [], effectCursor: 0 };

  store.formDirty = environment.formDirty === true;
  store.appUser = environment.appUser === undefined ? { usuario_id: "user-synthetic" } : environment.appUser;
  store.window = { localStorage: environment.storage ?? null, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => true };

  store.router = {
    push: (href) => store.navigations.push(href),
    refresh: () => {},
    back: () => store.navigations.push("back"),
  };

  store.fetch = async (url, init) => {
    const method = init.method ?? "GET";
    const call = { method, url, body: typeof init.body === "string" ? JSON.parse(init.body) : init.body, headers: init.headers ?? {}, signal: init.signal };

    store.calls.push(call);

    return respond(call, store.calls.length);
  };

  const render = () => {
    globalThis.__formHarness = store;
    globalThis.window = store.window;
    store.cursor = 0;
    store.effectCursor = 0;

    return component({ organizationId: "org-synthetic", catalogId: "cat-synthetic", ...props });
  };

  const elements = (predicate) => {
    const found = [];

    walk(render(), (element) => predicate(element) && found.push(element));

    return found;
  };

  const isControl = (element) => Boolean(element.props.name) && (element.type === "input" || element.type === "select" || element.type?.name === "UploadZone");

  function formEntries() {
    const entries = new Map();

    for (const element of elements(isControl)) {
      const { name, type, disabled } = element.props;

      if (disabled) {
        continue;
      }

      if (element.type?.name === "UploadZone") {
        entries.set(name, store.files[name] ?? new File([], ""));
        continue;
      }

      let value = String(store.typed[name] ?? element.props.value ?? element.props.defaultValue ?? "");

      if (type === "datetime-local") {
        value = sanitizeDateTimeLocal(value);
      } else if (element.type === "input") {
        value = value.replace(/[\r\n]/g, "");
      }

      entries.set(name, value);
    }

    return entries;
  }

  const textOf = (node) => (Array.isArray(node) ? node.map(textOf).join("") : typeof node === "string" ? node : node?.props ? textOf(node.props.children) : "");

  return {
    // Ejecuta los efectos del montaje (como al abrir la pagina); devuelve su limpieza (como al salir).
    mount() {
      render();

      const cleanups = store.effects.map((effect) => effect());

      return () => cleanups.forEach((cleanup) => cleanup?.());
    },
    // Aviso de la operacion pendiente (titulo y texto) o null.
    notice() {
      const [element] = elements((item) => item.props["data-operation-notice"] !== undefined);

      return element ? { title: element.props.title, tone: element.props.tone, text: textOf(element.props.children) } : null;
    },
    // TODOS los elementos con los que se puede interactuar, aparte de los campos: tipo y texto; mas las acciones colgadas de un aviso.
    controls: () =>
      elements((item) => item.type === "button" || item.type === "a" || ["LoadingButton", "Link", "LinkComponent", "ConfirmDialog"].includes(item.type?.name) || item.props.actions !== undefined).map(
        (item) => `${item.type?.name ?? item.type}:${textOf(item.props.children)}`
      ),
    // Ejecuta el efecto de foco (el ultimo declarado) con un `document` simulado: null = no hay aviso; si no, cuantas veces recibio el foco.
    focusNotice(fakeDocument) {
      const [wrapper] = elements((item) => item.props.tabIndex === -1 && item.props.ref !== undefined);

      if (!wrapper) {
        return null;
      }

      let focused = 0;

      wrapper.props.ref.current = { focus: () => (focused += 1) };
      render();

      const RealDocument = globalThis.document;

      globalThis.document = fakeDocument;

      try {
        store.effects[store.effectCursor - 1]();
      } finally {
        globalThis.document = RealDocument;
      }

      return focused;
    },
    // Lo que el formulario declara a la proteccion de cambios sin guardar.
    unsaved() {
      render();

      return store.unsaved;
    },
    // Ejecuta el efecto que lleva a la vista el aviso general; devuelve con que opciones se desplazo (o null si no hay aviso).
    revealAlert(fakeDocument) {
      const [wrapper] = elements((item) => item.props["data-form-message"] !== undefined);

      if (!wrapper) {
        return null;
      }

      let options = null;

      wrapper.props.ref.current = { focus: () => {}, scrollIntoView: (value) => (options = value) };
      render();

      const RealDocument = globalThis.document;

      globalThis.document = fakeDocument;

      try {
        store.effects.slice(0, store.effectCursor).find((effect) => String(effect).includes("scrollIntoView"))?.();
      } finally {
        globalThis.document = RealDocument;
      }

      return options;
    },
    // La accion Cancelar de siempre.
    cancel() {
      const [button] = elements((item) => item.type === "button" && textOf(item.props.children) === "Cancelar");

      button.props.onClick();
    },
    locked: () => elements((item) => item.props["data-record-fields"] !== undefined)[0].props.inert,
    elements,
    calls: store.calls,
    navigations: store.navigations,
    posts: () => store.calls.filter((call) => call.method === "POST" && /\/records$/.test(call.url)),
    puts: () => store.calls.filter((call) => call.method === "PUT"),
    uploads: () => store.calls.filter((call) => call.method === "POST" && call.url.includes("/images/")),
    // Valor que el navegador mostraria en el control.
    shown: (name) => formEntries().get(name),
    step: (name) => elements((item) => isControl(item) && item.props.name === name)[0]?.props.step,
    // El usuario escribe: un control controlado recibe onChange; uno no controlado guarda lo escrito.
    type(name, value) {
      const [element] = elements((item) => isControl(item) && item.props.name === name);

      if (element.props.value !== undefined && element.props.onChange) {
        element.props.onChange({ target: { value, selectionStart: value.length } });
      } else {
        store.typed[name] = value;
      }
    },
    chooseFile(name, file = new File(["synthetic"], "foto.jpg", { type: "image/jpeg" })) {
      store.files[name] = file;
    },
    async submit() {
      const form = render();
      const RealFormData = globalThis.FormData;
      const entries = formEntries();
      const token = {};

      globalThis.FormData = class {
        constructor(source) {
          this.map = source === token ? entries : new Map();
        }
        get(name) {
          return this.map.has(name) ? this.map.get(name) : null;
        }
        append(name, value) {
          this.map.set(name, value);
        }
      };

      try {
        await form.props.onSubmit({ preventDefault() {}, currentTarget: token });
      } finally {
        globalThis.FormData = RealFormData;
      }
    },
    // «Guardar y agregar otro»: su clic llama a `requestSubmit` del formulario real; aqui ese metodo ejecuta el mismo envio.
    async submitAnother() {
      const [form] = elements((item) => item.type === "form");
      let pending;

      form.props.ref.current = { requestSubmit: () => (pending = this.submit()), querySelector: () => null };

      const [button] = elements((item) => item.type?.name === "LoadingButton" && item.props.children === "Guardar y agregar otro");

      button.props.onClick();
      await pending;
    },
    // Error visible de cada campo (FormField), en el orden de la pantalla.
    fieldErrors: () => Object.fromEntries(elements((item) => item.type?.name === "FormField" && item.props.error).map((item) => [item.props.htmlFor, item.props.error])),
    // Campo al que el formulario pide llevar el foco tras una validacion.
    focusTarget: () => elements((item) => item.props["data-error-focus"] !== undefined)[0]?.props["data-error-focus"],
    // Texto de las alertas visibles.
    alerts: () => elements((element) => element.type?.name === "Alert").map((element) => textOf(element.props.children)).join(" | "),
    submitButton: () => elements((element) => element.props.type === "submit")[0]?.props,
  };
}
