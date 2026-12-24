// Chrome sin interfaz por el protocolo de depuracion, sin red, y las ayudas que viven en la pagina (compartido por run.mjs y v3.mjs).
import { spawn } from "node:child_process";
import { existsSync, readFileSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";

export const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

export async function launch(profile) {
  const CHROME = process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe";
  const portFile = join(resolve(profile), "DevToolsActivePort");

  rmSync(portFile, { force: true });
  const chrome = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--allow-file-access-from-files", "--proxy-server=http://127.0.0.1:9", "--window-size=1280,900",
    "--remote-debugging-port=0", `--user-data-dir=${resolve(profile)}`, "about:blank"], { stdio: "ignore" });

  for (let turn = 0; turn < 100 && !existsSync(portFile); turn += 1) await sleep(100);

  const port = readFileSync(portFile, "utf8").split("\n")[0];
  const page = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((target) => target.type === "page");
  const socket = new WebSocket(page.webSocketDebuggerUrl);
  const waiting = new Map();
  let next = 0;

  await new Promise((done) => socket.addEventListener("open", done, { once: true }));
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);

    // Tras teclas reales, salir de una pantalla con cambios abre el aviso nativo del navegador: se acepta para seguir con el caso siguiente.
    if (message.method === "Page.javascriptDialogOpening") {
      next += 1;
      socket.send(JSON.stringify({ id: next, method: "Page.handleJavaScriptDialog", params: { accept: true } }));
    }

    waiting.get(message.id)?.(message);
  });

  const send = (method, params = {}) => new Promise((done) => {
    next += 1;
    waiting.set(next, done);
    socket.send(JSON.stringify({ id: next, method, params }));
  });

  await send("Page.enable");

  return {
    send,
    // Ejecuta un guion asincrono con las ayudas; lanza si la pagina lanza.
    run: async (script) => {
      const reply = await send("Runtime.evaluate", { expression: `(async () => { ${HELPERS}\n${script}\n })()`, awaitPromise: true, returnByValue: true });
      const failure = reply.result?.exceptionDetails;

      if (failure) throw new Error((failure.exception?.description ?? failure.text).split("\n")[0]);

      return reply.result?.result?.value;
    },
    open: async (url) => {
      await send("Page.navigate", { url: "about:blank" });
      await sleep(100);
      await send("Page.navigate", { url });

      for (let turn = 0; turn < 80; turn += 1) {
        const ready = await send("Runtime.evaluate", { expression: "location.href.includes('index.html') && !!window.__calls && !!document.querySelector('main')", returnByValue: true });

        if (ready.result?.result?.value) break;
        await sleep(50);
      }

      await sleep(400);
    },
    close: () => {
      socket.close();
      chrome.kill();
    },
  };
}

// Ayudas que viven en la pagina.
export const HELPERS = `
const sleep = (ms = 120) => new Promise((done) => setTimeout(done, ms));
const norm = (text) => (text ?? "").replace(/\\s+/g, " ").trim();
const all = (selector) => [...document.querySelectorAll(selector)];
const text = () => norm(document.body.innerText);
const label = (node) => norm(node.getAttribute("aria-label") ?? node.textContent);
const buttons = (name) => all("button").filter((node) => label(node).startsWith(name));
const button = (name) => buttons(name)[0];
const until = async (check, what) => { for (let turn = 0; turn < 60; turn += 1) { if (check()) return; await sleep(50); } throw new Error("No ocurrio: " + what); };
const click = async (node) => { if (!node) throw new Error("No existe el control"); node.click(); await sleep(); };
const press = (name) => click(button(name));
const type = async (node, value) => {
  if (!node) throw new Error("No existe el campo para " + value);
  const proto = node instanceof HTMLSelectElement ? HTMLSelectElement : node instanceof HTMLTextAreaElement ? HTMLTextAreaElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(node, value);
  node.dispatchEvent(new Event(node instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  await sleep();
};
const field = (id) => document.getElementById(id);
const cells = () => all('input[aria-label^="Nuevo valor"]');
const cell = (row) => cells().find((node) => node.getAttribute("aria-label").includes(row));
const checkbox = (name) => all("label").find((node) => norm(node.textContent) === name)?.querySelector("input");
const calls = (name) => window.__calls.filter((item) => item.name === name);
const dialog = () => document.querySelector('[role="dialog"], [role="alertdialog"]');
const check = (condition, what) => { if (!condition) throw new Error(what); };
`;
