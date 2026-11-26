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
    export function useEffect() {}
  `,
  navigation: `export function useRouter() { return globalThis.__formHarness.router; }`,
  authFetch: `export function authFetch(url, init) { return globalThis.__formHarness.fetch(url, init ?? {}); }`,
  guard: `
    import { useState } from "./react.mjs";
    import { createActionGuard } from "../lib/asyncAction.mjs";
    export function useSubmitGuard() { return useState(createActionGuard)[0]; }
  `,
};

const REPLACED = { react: "./react.mjs", "next/navigation": "./navigation.mjs", "@/lib/authFetch": "./authFetch.mjs", "@/lib/useGuardedAction": "./guard.mjs" };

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

// `respond(call)` devuelve una Response o lanza (fallo de red). Cada llamada queda en `calls` como { method, url, body }.
export async function mountRecordForm(props, respond) {
  component ??= await compileComponent();

  const store = { slots: [], cursor: 0, calls: [], navigations: [], files: {}, typed: {} };

  store.router = {
    push: (href) => store.navigations.push(href),
    refresh: () => {},
    back: () => store.navigations.push("back"),
  };

  store.fetch = async (url, init) => {
    const method = init.method ?? "GET";
    const call = { method, url, body: typeof init.body === "string" ? JSON.parse(init.body) : init.body };

    store.calls.push(call);

    return respond(call, store.calls.length);
  };

  const render = () => {
    globalThis.__formHarness = store;
    store.cursor = 0;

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
    // Texto de las alertas visibles.
    alerts: () => elements((element) => element.type?.name === "Alert").map((element) => textOf(element.props.children)).join(" | "),
    submitButton: () => elements((element) => element.props.type === "submit")[0]?.props,
  };
}
