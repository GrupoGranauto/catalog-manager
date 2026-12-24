// V3 (CA-13): capturas 1440/1280/1024/768/375 claro y oscuro con desbordes, recorrido solo con teclado y contraste AA. Doble sintetico, sin red.
//   node tests/harness/objective-plans/v3.mjs <carpeta compilada> <perfil temporal> <carpeta de capturas> [capturas|teclado|contraste]
import { mkdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

import { launch, sleep } from "./cdp.mjs";

const [ui, profile, shots, only] = process.argv.slice(2);
const base = pathToFileURL(join(resolve(ui), "index.html")).href;
const WIDTHS = [1440, 1280, 1024, 768, 375];
const THEMES = ["light", "dark"];
const GRID = 'await until(() => text().includes("Antes de publicar"), "la cuadricula");';
const FIRST = 'cell("Centro demo · Modelo A")';
const radio = (name) => `all('[role="radio"]').find((node) => label(node) === "${name}")`;

// [clave, consulta, preparacion, es un dialogo]
const SCREENS = [
  ["captura", "vista=plan&sesion=ana", `${GRID} await type(${FIRST}, "45");`],
  ["aprobacion", "vista=plan&sesion=beto&escenario=revision", GRID],
  ["cerrado", "vista=plan&sesion=ana&escenario=cerrado", GRID],
  ["configuracion", "vista=plan&sesion=mix", `${GRID} await click(${radio("Configuración")}); await until(() => field("dim-field-0")?.options.length > 1, "config");`],
  ["alta_plan", "vista=nuevo&sesion=beto", `await until(() => field("plan-dataset")?.options.length > 1, "alta"); await press("Crear plan");`],
  ["selector", "vista=catalogo&sesion=ana&bandera=1", `await until(() => ${radio("Objetivos")}, "alta"); await click(${radio("Objetivos")});`],
  ["dialogo_sin_guardar", "vista=plan&sesion=mix", `${GRID} await type(${FIRST}, "45"); await click(${radio("Configuración")});`, true],
  ["dialogo_historial", "vista=plan&sesion=beto", `${GRID} await click(buttons("Historial de")[0]); await until(() => text().includes("Versión 1"), "historial");`, true],
  ["dialogo_anulacion", "vista=plan&sesion=beto&escenario=cerrado", `${GRID} await click(buttons("Aprobar anulación de")[0]);`, true],
];

const OVERFLOW = `
  const width = document.documentElement.clientWidth;
  const inScroller = (node) => { for (let up = node.parentElement; up; up = up.parentElement) if (/(auto|scroll|hidden)/.test(getComputedStyle(up).overflowX)) return true; return false; };
  const out = all("main *, [role=dialog] *, [role=alertdialog] *").filter((node) => { const box = node.getBoundingClientRect(); return box.width > 1 && (box.right > width + 1 || box.left < -1) && !inScroller(node); });
  const inner = all('[role="region"]').filter((node) => node.scrollWidth > node.clientWidth + 1).map((node) => node.scrollWidth - node.clientWidth);
  return { page: document.documentElement.scrollWidth - width, out: out.slice(0, 3).map((node) => node.tagName + " " + label(node).slice(0, 40)), outCount: out.length, inner };
`;

// Contraste de cada texto visible: los colores (cualquier formato CSS) se componen en un lienzo para obtener sRGB.
const CONTRAST = `
  const canvas = document.createElement("canvas"); canvas.width = canvas.height = 1;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  const paint = (color) => { context.fillStyle = color; context.fillRect(0, 0, 1, 1); return [...context.getImageData(0, 0, 1, 1).data].slice(0, 3); };
  const luminance = (rgb) => { const [r, g, b] = rgb.map((v) => v / 255).map((v) => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };
  const scope = document.querySelector('[role="dialog"], [role="alertdialog"]') ?? document.body;
  const found = [];
  let measured = 0;
  for (const node of scope.querySelectorAll("*")) {
    const own = [...node.childNodes].filter((child) => child.nodeType === 3).map((child) => child.textContent).join("").trim();
    const value = node.matches("input:not([type=checkbox]):not([type=month]):not([type=date]), textarea, select") ? (node.selectedOptions?.[0]?.textContent ?? node.value) : "";
    if ((!own && !value) || node.closest("option, .sr-only, [aria-hidden=true]")) continue;
    const box = node.getBoundingClientRect(), style = getComputedStyle(node);
    if (box.width < 2 || box.height < 2 || style.visibility === "hidden") continue;
    if (node.closest(":disabled, [aria-disabled=true]")) continue;
    const chain = []; let opacity = 1;
    for (let up = node; up; up = up.parentElement) { const s = getComputedStyle(up); chain.unshift(s.backgroundColor); opacity *= Number(s.opacity); }
    context.clearRect(0, 0, 1, 1); paint("#fff");
    let back; for (const color of chain) back = paint(color);
    context.globalAlpha = opacity; const front = paint(style.color); context.globalAlpha = 1;
    const size = parseFloat(style.fontSize), large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
    const measure = ratio(front, back);
    measured += 1;
    if (measure < (large ? 3 : 4.5)) found.push(norm(own || value).slice(0, 40) + " | " + measure.toFixed(2) + " | " + size + "px | rgb(" + front + ") sobre rgb(" + back + ")");
  }
  return { measured, found: [...new Set(found)] };
`;

const report = { capturas: [], contraste: {}, teclado: [] };
const page = await launch(profile);
const resize = (width, height) => page.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });

async function prepare(query, setup, theme = "light") {
  await page.open(`${base}?${query}&tema=${theme}`);
  await page.run(setup);
  await sleep(250);
}

const key = async (name, code, keyCode, text, modifiers = 0) => {
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", key: name, code, windowsVirtualKeyCode: keyCode, text, modifiers });
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", key: name, code, windowsVirtualKeyCode: keyCode, modifiers });
  await sleep(40);
};
const tab = () => key("Tab", "Tab", 9);
const enter = () => key("Enter", "Enter", 13, "\r");
const escape = () => key("Escape", "Escape", 27);
const right = () => key("ArrowRight", "ArrowRight", 39);

// Que tiene el foco y si se ve: contorno o sombra.
const FOCUS = `
  const node = document.activeElement;
  if (!node || node === document.body) return null;
  if (!node.dataset.seen) node.dataset.seen = String(Math.random()).slice(2, 10);
  const style = getComputedStyle(node);
  const visible = (style.outlineStyle !== "none" && parseFloat(style.outlineWidth) > 0) || style.boxShadow !== "none";
  return { id: node.dataset.seen, name: (node.tagName + " " + (node.id || label(node))).slice(0, 60), visible, inDialog: Boolean(node.closest('[role="dialog"], [role="alertdialog"]')) };
`;
const EXPECTED = `
  const nodes = all('main a[href], main button, main input, main select, main textarea, main [tabindex="0"]').filter((node) => !node.disabled && node.tabIndex >= 0 && node.getClientRects().length && getComputedStyle(node).visibility !== "hidden");
  return nodes.map((node) => { if (!node.dataset.seen) node.dataset.seen = String(Math.random()).slice(2, 10); return { id: node.dataset.seen, name: (node.tagName + " " + (node.id || label(node))).slice(0, 60) }; });
`;

try {
  if (!only || only === "capturas" || only === "contraste") {
    mkdirSync(shots, { recursive: true });

    for (const [screen, query, setup, isDialog] of SCREENS) {
      for (const width of WIDTHS) {
        for (const theme of THEMES) {
          await resize(width, 900);
          await prepare(query, setup, theme);

          if (only !== "contraste") {
            const measure = await page.run(OVERFLOW);
            const image = await page.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: !isDialog });

            writeFileSync(join(shots, `${screen}_${width}_${theme}.png`), Buffer.from(image.result.data, "base64"));
            report.capturas.push({ screen, width, theme, ...measure });
          }

          // El contraste no depende del ancho salvo por lo que se oculta: escritorio y telefono.
          if (only !== "capturas" && (width === 1280 || width === 375)) {
            const result = await page.run(CONTRAST);

            report.contraste[`${screen}_${width}_${theme}`] = result;
          }
        }
      }
    }
  }

  if (!only || only === "teclado") {
    await resize(1280, 900);

    for (const [screen, query, setup] of SCREENS.filter((item) => !item[3])) {
      await prepare(query, setup);
      await page.run("document.activeElement?.blur(); window.scrollTo(0, 0); return null;");
      const expected = await page.run(EXPECTED);
      const seen = new Map();

      let previous = null;

      for (let turn = 0; turn < expected.length * 4 + 15; turn += 1) {
        await tab();
        const focus = await page.run(FOCUS);

        if (focus) {
          if (seen.has(focus.id) && focus.id !== previous && focus.id === seen.keys().next().value) break;
          if (!seen.has(focus.id)) seen.set(focus.id, focus);
        }

        previous = focus?.id;
      }

      report.teclado.push({
        screen, total: expected.length, reached: expected.filter((item) => seen.has(item.id)).length,
        missing: expected.filter((item) => !seen.has(item.id)).map((item) => item.name), invisible: [...seen.values()].filter((item) => !item.visible).map((item) => item.name),
      });
    }

    // Dialogos: se abren con Intro desde su disparador, retienen el foco, Escape los cierra y el foco vuelve.
    const dialogs = [
      ["historial", "vista=plan&sesion=beto", `${GRID} buttons("Historial de")[0].focus();`, "Historial de"],
      ["anulacion", "vista=plan&sesion=beto&escenario=cerrado", `${GRID} buttons("Aprobar anulación de")[0].focus();`, "Aprobar anulación de"],
      ["sin guardar (cambio de periodo)", "vista=plan&sesion=ana", `${GRID} await type(${FIRST}, "45"); field("grid-period").focus();`, "grid-period"],
      ["sin guardar (cambio de vista)", "vista=plan&sesion=mix", `${GRID} await type(${FIRST}, "45"); ${radio("Captura")}.focus();`, "radio"],
    ];

    for (const [name, query, setup, trigger] of dialogs) {
      await prepare(query, setup);

      if (name.includes("periodo")) await page.run('await type(field("grid-period"), "2029-12"); return null;');
      else if (name.includes("vista")) await right();
      else await enter();

      await sleep(300);
      const opened = await page.run("return Boolean(dialog());");
      let inside = true, visible = true;
      const path = [];

      for (let turn = 0; turn < 8 && opened; turn += 1) {
        await tab();
        const focus = await page.run(FOCUS);

        inside &&= Boolean(focus?.inDialog);
        path.push(focus ? `${focus.inDialog ? "" : "FUERA "}${focus.name}` : "(sin foco)");
        visible &&= Boolean(focus?.visible);
      }

      await escape();
      await sleep(400);
      const after = await page.run('return { closed: !dialog(), focus: document.activeElement === document.body ? "body" : (document.activeElement.id || label(document.activeElement)).slice(0, 60), radio: document.activeElement.getAttribute("role") };');

      report.teclado.push({ screen: `dialogo ${name}`, opened, inside, visible, path: inside ? undefined : path, closed: after.closed, focus: after.focus, returned: trigger === "radio" ? after.radio === "radio" : after.focus.startsWith(trigger) });
    }
  }
} finally {
  page.close();
}

const bad = report.capturas.filter((item) => item.page > 0 || item.outCount > 0);
const contrast = {};

for (const [where, result] of Object.entries(report.contraste)) {
  for (const found of result.found) (contrast[`${where.endsWith("dark") ? "oscuro" : "claro"} | ${found}`] ??= []).push(where.replace(/_(light|dark)$/, ""));
}

console.log(`capturas: ${report.capturas.length}; con desplazamiento o recorte de pagina: ${bad.length}`);
for (const item of bad) console.log("  ", item.screen, item.width, item.theme, "pagina +" + item.page, item.outCount, item.out.join(" ; "));
console.log("desplazamiento interno de la cuadricula:", [...new Set(report.capturas.filter((item) => item.inner.length).map((item) => `${item.screen}@${item.width}:+${Math.max(...item.inner)}`))].join(", ") || "ninguno");
console.log(`contraste: ${Object.values(report.contraste).reduce((sum, item) => sum + item.measured, 0)} textos medidos; ${Object.keys(contrast).length} combinaciones bajo AA`);
for (const [found, where] of Object.entries(contrast).slice(0, 40)) console.log("  ", found, "->", [...new Set(where)].slice(0, 4).join(","));
console.log("teclado:");
for (const item of report.teclado) console.log("  ", JSON.stringify(item));
writeFileSync(join(shots, `informe${only ? `_${only}` : ""}.json`), JSON.stringify(report, null, 1));
