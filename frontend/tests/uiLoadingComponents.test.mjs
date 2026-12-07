// Fase 2, Paso A: AutoInsightsLoader, LoadingButton y SegmentedControl (`npm test`). Se prueba el comportamiento observable: el HTML que se renderiza y las funciones puras.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { btnDanger, btnPrimary, btnSecondary } from "../src/components/ui/buttons.ts";
import {
  LOADER_ASPECT,
  LOADER_CYCLE_MS,
  LOADER_DEFAULT_LABEL,
  LOADER_CORNER_RADIUS,
  LOADER_MODULE_PATHS,
  LOADER_MODULE_VERTICES,
  LOADER_SLANT,
  LOADER_STEP_MS,
  LOADER_VIEWBOX,
  LOADER_VIEWBOX_HEIGHT,
  LOADER_VIEWBOX_WIDTH,
  loaderAnnouncement,
  moduleDelay,
} from "../src/lib/autoInsightsLoader.ts";
import { buttonState, shouldRunClick } from "../src/lib/loadingButton.ts";
import { nextSegmentIndex, tabStopIndex } from "../src/lib/segmentedControl.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const { default: AutoInsightsLoader } = await loadTsx("@/components/ui/AutoInsightsLoader");
const { default: LoadingButton } = await loadTsx("@/components/ui/LoadingButton");
const { default: SegmentedControl } = await loadTsx("@/components/ui/SegmentedControl");

const html = (element) => renderToStaticMarkup(element);
const count = (text, needle) => text.split(needle).length - 1;

// --- AutoInsightsLoader -------------------------------------------------------------------------------------------------

const numbers = (path) => (path.match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);

test("el loader dibuja los seis modulos del isotipo oficial como paralelogramos inclinados", () => {
  const markup = html(AutoInsightsLoader({}));

  assert.equal(count(markup, "<path"), 6);
  assert.equal(count(markup, 'class="ai-loader-tile"'), 6);
  assert.equal(LOADER_MODULE_PATHS.length, 6);
  assert.equal(LOADER_MODULE_VERTICES.length, 6);

  // Proteccion contra volver a la aproximacion anterior (cuadrados 100x100 con skewX) o a cualquier dibujo por trazo/transformacion.
  assert.doesNotMatch(markup, /<rect|<polygon/);
  assert.doesNotMatch(markup, /skewX|transform=|stroke/);

  LOADER_MODULE_PATHS.forEach((path, index) => {
    assert.ok(markup.includes(` d="${path}"`));

    const [tl, tr, br, bl] = LOADER_MODULE_VERTICES[index];

    assert.equal(tl[1], tr[1], "borde superior horizontal");
    assert.equal(bl[1], br[1], "borde inferior horizontal");
    assert.ok(Math.abs(tr[0] - tl[0] - (br[0] - bl[0])) < 0.2, "lados paralelos de igual longitud");

    // Inclinacion consistente en todos los modulos (los bordes laterales caen hacia la izquierda).
    assert.ok(Math.abs((tl[0] - bl[0]) / (bl[1] - tl[1]) - LOADER_SLANT) < 0.01, `inclinacion modulo ${index + 1}`);
    assert.ok(Math.abs((tr[0] - br[0]) / (br[1] - tr[1]) - LOADER_SLANT) < 0.01);

    // Proporciones del isotipo oficial: ~133 x ~113, es decir, mas anchos que altos (no cuadrados).
    const ratio = (tr[0] - tl[0]) / (bl[1] - tl[1]);

    assert.ok(ratio > 1.1 && ratio < 1.25, `proporcion ${ratio}`);

    // Esquinas redondeadas: el contorno usa arcos de radio LOADER_CORNER_RADIUS.
    assert.ok(path.includes(`A${LOADER_CORNER_RADIUS} ${LOADER_CORNER_RADIUS} 0 0 1`));
  });

  assert.ok(LOADER_CORNER_RADIUS > 8 && LOADER_CORNER_RADIUS < 14);
});

test("composicion oficial: celdas (columna, fila) (0,0) (2,0) (1,1) (3,1) (2,2) (1,3) y hueco central", () => {
  const rows = LOADER_MODULE_VERTICES.map(([tl]) => tl[1]);
  const distinctRows = [...new Set(rows)].sort((x, y) => x - y);

  assert.equal(distinctRows.length, 4, "cuatro filas");
  assert.deepEqual(rows.map((y) => distinctRows.indexOf(y)), [0, 0, 1, 1, 2, 3]);

  // Columna de cada modulo: se descuenta la inclinacion y las posiciones caen en una rejilla de paso constante.
  const origin = LOADER_MODULE_VERTICES[0][0];
  const pitch = (LOADER_MODULE_VERTICES[1][0][0] - origin[0]) / 2;
  const columns = LOADER_MODULE_VERTICES.map(([tl]) => (tl[0] + LOADER_SLANT * tl[1] - (origin[0] + LOADER_SLANT * origin[1])) / pitch);

  assert.deepEqual(columns.map(Math.round), [0, 2, 1, 3, 2, 1]);

  for (const column of columns) {
    assert.ok(Math.abs(column - Math.round(column)) < 0.05, "alineado a la rejilla");
  }

  // El hueco central (celda 2,1) queda libre y los modulos vecinos se tocan en sus esquinas: la silueta es una sola pieza.
  const [m2, , m3, , m4] = [LOADER_MODULE_VERTICES[2], 0, LOADER_MODULE_VERTICES[3], 0, LOADER_MODULE_VERTICES[4]];

  assert.ok(m2[1][0] < LOADER_MODULE_VERTICES[1][3][0] + 8, "el modulo (1,1) llega al borde izquierdo del hueco");
  assert.ok(m3[0][0] > m2[1][0] + pitch * 0.9, "hay un hueco entre los modulos (1,1) y (3,1)");
  assert.ok(m4[0][1] >= m2[3][1] - 4, "el modulo (2,2) arranca donde termina el hueco");
});

test("viewBox del PNG oficial (512 x 452): el isotipo queda completo, sin recorte, con margen pequeno", () => {
  assert.equal(LOADER_VIEWBOX, "0 0 512 452");
  assert.match(html(AutoInsightsLoader({})), /viewBox="0 0 512 452"/);

  const values = LOADER_MODULE_PATHS.map((path) => numbers(path.replace(/A[\d.]+ [\d.]+ 0 0 1/g, "")));
  const xs = values.flatMap((n) => n.filter((_v, i) => i % 2 === 0));
  const ys = values.flatMap((n) => n.filter((_v, i) => i % 2 === 1));

  assert.ok(Math.min(...xs) >= 0 && Math.min(...ys) >= 0, "sin recorte arriba ni a la izquierda");
  assert.ok(Math.max(...xs) <= LOADER_VIEWBOX_WIDTH && Math.max(...ys) <= LOADER_VIEWBOX_HEIGHT, "sin recorte abajo ni a la derecha");
  assert.ok(Math.min(...xs) < 6 && Math.min(...ys) < 6, "margen pequeno arriba/izquierda");
  assert.ok(LOADER_VIEWBOX_WIDTH - Math.max(...xs) < 6 && LOADER_VIEWBOX_HEIGHT - Math.max(...ys) < 6, "margen pequeno abajo/derecha");
});

test("CSP: el loader no genera ningun atributo style ni retraso en linea (style-src-attr los descarta)", () => {
  for (const props of [{}, { size: "sm" }, { size: "lg", label: "Guardando..." }, { decorative: true }]) {
    const markup = html(AutoInsightsLoader(props));

    assert.doesNotMatch(markup, /\sstyle=/, JSON.stringify(props));
    assert.doesNotMatch(markup, /animation-delay|animationDelay/i);
    assert.equal(count(markup, 'class="ai-loader-tile"'), 6);
  }

  const component = source("components/ui/AutoInsightsLoader.tsx");

  assert.doesNotMatch(component, /style=|CSSProperties|animationDelay/);
});

test("los modulos se resaltan en secuencia: cada tesela tiene su retraso por :nth-child en globals.css (index * LOADER_STEP_MS)", () => {
  const css = source("app/globals.css");

  LOADER_MODULE_PATHS.forEach((_module, index) => {
    const rule = css.match(new RegExp(`\\.ai-loader-tile:nth-child\\(${index + 1}\\) \\{([^}]*)\\}`));

    assert.ok(rule, `regla nth-child(${index + 1})`);
    assert.match(rule[1], new RegExp(`animation-delay: ${moduleDelay(index)};`), `modulo ${index + 1}`);
  });

  assert.doesNotMatch(css, /\.ai-loader-tile:nth-child\(7\)/, "solo seis modulos");
  assert.equal(moduleDelay(0), "0ms");
  assert.equal(moduleDelay(5), `${5 * LOADER_STEP_MS}ms`);
  assert.ok(LOADER_STEP_MS * LOADER_MODULE_PATHS.length < LOADER_CYCLE_MS, "todos se resaltan antes de terminar el ciclo");
});

test("con etiqueta la muestra y la anuncia como estado; el dibujo queda oculto a los lectores", () => {
  const markup = html(AutoInsightsLoader({ label: "Guardando cambios..." }));

  assert.match(markup, /role="status"/);
  assert.match(markup, /aria-live="polite"/);
  assert.match(markup, />Guardando cambios\.\.\.</);
  assert.match(markup, /<svg[^>]*aria-hidden="true"/);
  assert.doesNotMatch(markup, /sr-only/);
});

test("sin etiqueta el indicador no queda mudo: texto por defecto solo para lectores de pantalla", () => {
  for (const label of [undefined, "", "   "]) {
    const markup = html(AutoInsightsLoader({ label }));

    assert.match(markup, /role="status"/);
    assert.ok(markup.includes(`<span class="sr-only">${LOADER_DEFAULT_LABEL}</span>`));
  }

  assert.equal(loaderAnnouncement("  Importando archivo...  "), "Importando archivo...");
  assert.equal(loaderAnnouncement(null), LOADER_DEFAULT_LABEL);
});

test("tamanos sm, md y lg: solo cambia la altura; el ancho sale de la proporcion del isotipo (nunca se deforma ni se recorta)", () => {
  assert.match(html(AutoInsightsLoader({ size: "sm" })), /h-4 w-auto/);
  assert.match(html(AutoInsightsLoader({ size: "md" })), /h-8 w-auto/);
  assert.match(html(AutoInsightsLoader({ size: "lg" })), /h-14 w-auto/);
  assert.match(html(AutoInsightsLoader({})), /h-8 w-auto/, "md por omision");
  assert.ok(Math.abs(LOADER_ASPECT - 512 / 452) < 1e-9);
});

test("el loader decorativo es solo el dibujo: sin rol ni texto (lo comunica quien lo contiene)", () => {
  const markup = html(AutoInsightsLoader({ decorative: true, label: "Ignorada" }));

  assert.doesNotMatch(markup, /role=/);
  assert.doesNotMatch(markup, /aria-live/);
  assert.doesNotMatch(markup, /Ignorada/);
  assert.equal(count(markup, "<path"), 6);
});

test("prefers-reduced-motion: el isotipo queda completo, fijo y visible, y la animacion solo usa opacidad", () => {
  const css = source("app/globals.css");
  const keyframes = css.match(/@keyframes ai-loader-tile \{([\s\S]*?)\n\}\n/)[1];

  assert.doesNotMatch(keyframes, /rotate|blur|drop-shadow|gradient/);
  assert.match(keyframes, /opacity/);
  assert.doesNotMatch(keyframes, /scale|transform|translate|skew/);

  const reduced = css.match(/@media \(prefers-reduced-motion: reduce\) \{([\s\S]*?)\n\}\n/)[1];

  assert.match(reduced, /\.ai-loader-tile \{[^}]*animation: none !important;[^}]*opacity: 1;/);
});

// --- LoadingButton ------------------------------------------------------------------------------------------------------

test("boton en reposo: habilitado, sin aria-busy y con su texto", () => {
  const markup = html(LoadingButton({ children: "Guardar cambios", loadingLabel: "Guardando..." }));

  assert.doesNotMatch(markup, /\sdisabled=""/);
  assert.doesNotMatch(markup, /aria-busy/);
  assert.match(markup, /type="button"/);
  assert.match(markup, /Guardar cambios/);
});

test("boton cargando: deshabilitado, aria-busy, loader pequeno y el texto del proceso", () => {
  const markup = html(LoadingButton({ loading: true, loadingLabel: "Guardando...", children: "Guardar cambios" }));

  assert.match(markup, /<button[^>]*disabled=""/);
  assert.match(markup, /aria-busy="true"/);
  assert.match(markup, /h-4 w-auto/);
  assert.match(markup, /Guardando\.\.\./);
  assert.equal(count(markup, "<path"), 6);
  assert.doesNotMatch(markup, /role="status"/, "el loader del boton es decorativo: el boton comunica el estado");
});

test("el ancho no cambia al cargar: los dos contenidos ocupan el mismo espacio y solo uno es visible", () => {
  const idle = html(LoadingButton({ children: "Crear campos", loadingLabel: "Creando..." }));
  const busy = html(LoadingButton({ loading: true, children: "Crear campos", loadingLabel: "Creando..." }));

  for (const markup of [idle, busy]) {
    assert.match(markup, /Crear campos/);
    assert.match(markup, /Creando\.\.\./);
    assert.equal(count(markup, "invisible"), 1, "exactamente uno de los dos contenidos esta oculto");
  }
});

test("sin loadingLabel conserva el texto normal junto al indicador", () => {
  const markup = html(LoadingButton({ loading: true, children: "Eliminar" }));

  assert.equal(count(markup, "Eliminar"), 2);
});

test("disabled propio se respeta y type/variante se pasan al boton", () => {
  assert.match(html(LoadingButton({ disabled: true, children: "Guardar" })), /<button[^>]*disabled=""/);
  assert.match(html(LoadingButton({ type: "submit", children: "Guardar" })), /type="submit"/);
  assert.ok(html(LoadingButton({ children: "x" })).includes(btnPrimary));
  assert.ok(html(LoadingButton({ variant: "secondary", children: "x" })).includes(btnSecondary));
  assert.ok(html(LoadingButton({ variant: "danger", children: "x" })).includes(btnDanger));
});

test("mientras carga no se ejecuta el callback, ni con clics repetidos; en reposo si", () => {
  let calls = 0;
  const onClick = () => {
    calls += 1;
  };
  const click = (element) => {
    let prevented = false;

    element.props.onClick({ preventDefault: () => (prevented = true) });

    return prevented;
  };

  const busy = LoadingButton({ loading: true, onClick, children: "Guardar" });

  assert.equal(click(busy), true);
  assert.equal(click(busy), true);
  assert.equal(click(busy), true);
  assert.equal(calls, 0);

  const disabled = LoadingButton({ disabled: true, onClick, children: "Guardar" });

  click(disabled);
  assert.equal(calls, 0);

  const idle = LoadingButton({ onClick, children: "Guardar" });

  assert.equal(click(idle), false);
  assert.equal(calls, 1);
});

test("el estado del boton: cargando implica deshabilitado y ocupado", () => {
  assert.deepEqual(buttonState({}), { disabled: false, busy: false });
  assert.deepEqual(buttonState({ loading: true }), { disabled: true, busy: true });
  assert.deepEqual(buttonState({ disabled: true }), { disabled: true, busy: false });
  assert.deepEqual(buttonState({ loading: true, disabled: false }), { disabled: true, busy: true });
  assert.equal(shouldRunClick(buttonState({ loading: true })), false);
  assert.equal(shouldRunClick(buttonState({})), true);
});

test("ningun componente nuevo usa temporizadores: el estado de carga depende del proceso real", () => {
  for (const file of ["components/ui/AutoInsightsLoader.tsx", "components/ui/LoadingButton.tsx", "components/ui/SegmentedControl.tsx", "lib/loadingButton.ts", "lib/autoInsightsLoader.ts"]) {
    assert.doesNotMatch(source(file), /setTimeout|setInterval|requestAnimationFrame/, file);
  }
});

// --- SegmentedControl ---------------------------------------------------------------------------------------------------

const modes = [
  { value: "normal", label: "Normal" },
  { value: "calculated", label: "Calculado" },
];

// SegmentedControl usa hooks: se renderiza con createElement (el resto de componentes no tiene hooks y se puede llamar como funcion).
const segmented = (props) => html(createElement(SegmentedControl, { value: "normal", onChange: () => {}, options: modes, ariaLabel: "Modalidad del campo", ...props }));

test("el control segmentado es un grupo de radios con nombre accesible y una opcion por valor", () => {
  const markup = segmented({});

  assert.match(markup, /role="radiogroup"/);
  assert.match(markup, /aria-label="Modalidad del campo"/);
  assert.equal(count(markup, 'role="radio"'), 2);
  assert.match(markup, />Normal</);
  assert.match(markup, />Calculado</);
});

test("solo la opcion seleccionada esta marcada y recibe Tab (tabindex itinerante)", () => {
  const markup = segmented({ value: "calculated" });
  const radios = [...markup.matchAll(/<button[^>]*role="radio"[^>]*>/g)].map((match) => match[0]);

  assert.equal(radios.length, 2);
  assert.match(radios[0], /aria-checked="false"/);
  assert.match(radios[0], /tabindex="-1"/);
  assert.match(radios[1], /aria-checked="true"/);
  assert.match(radios[1], /tabindex="0"/);
});

test("el grupo deshabilitado deshabilita todas las opciones; una opcion deshabilitada solo la suya", () => {
  const all = [...segmented({ disabled: true }).matchAll(/<button[^>]*role="radio"[^>]*>/g)].map((match) => match[0]);

  assert.ok(all.every((radio) => /disabled=""/.test(radio)));

  const one = [...segmented({ options: [modes[0], { ...modes[1], disabled: true }] }).matchAll(/<button[^>]*role="radio"[^>]*>/g)].map((match) => match[0]);

  assert.doesNotMatch(one[0], /\sdisabled=""/);
  assert.match(one[1], /disabled=""/);
});

test("las opciones son botones reales (no div) y no envian formularios", () => {
  const markup = segmented({});

  assert.equal(count(markup, "<button"), 2);
  assert.equal(count(markup, 'type="button"'), 2);
});

test("teclado: flechas y Home/End mueven la seleccion, saltan las deshabilitadas y dan la vuelta", () => {
  const three = [{}, { disabled: true }, {}];

  assert.equal(nextSegmentIndex(three, 0, "ArrowRight"), 2);
  assert.equal(nextSegmentIndex(three, 2, "ArrowRight"), 0);
  assert.equal(nextSegmentIndex(three, 0, "ArrowLeft"), 2);
  assert.equal(nextSegmentIndex(three, 2, "ArrowUp"), 0);
  assert.equal(nextSegmentIndex(three, 0, "ArrowDown"), 2);
  assert.equal(nextSegmentIndex(three, 2, "Home"), 0);
  assert.equal(nextSegmentIndex(three, 0, "End"), 2);
  assert.equal(nextSegmentIndex(three, 0, "Home"), null, "ya esta en la primera");
  assert.equal(nextSegmentIndex(three, 0, "Enter"), null);
  assert.equal(nextSegmentIndex(three, 0, "a"), null);
});

test("teclado: sin opciones habilitadas o con una sola no hay movimiento", () => {
  assert.equal(nextSegmentIndex([{ disabled: true }, { disabled: true }], 0, "ArrowRight"), null);
  assert.equal(nextSegmentIndex([{ disabled: true }, {}], 1, "ArrowRight"), null);
  assert.equal(nextSegmentIndex([], 0, "ArrowRight"), null);
  assert.equal(nextSegmentIndex([{}, {}], -1, "ArrowRight"), 0, "sin seleccion, hacia delante entra por la primera");
  assert.equal(nextSegmentIndex([{}, {}], -1, "ArrowLeft"), 1, "sin seleccion, hacia atras entra por la ultima");
});

test("tabindex itinerante: la seleccionada si se puede usar; si no, la primera habilitada", () => {
  assert.equal(tabStopIndex([{}, {}], 1), 1);
  assert.equal(tabStopIndex([{}, { disabled: true }], 1), 0);
  assert.equal(tabStopIndex([{}, {}], -1), 0);
  assert.equal(tabStopIndex([{ disabled: true }, {}], -1), 1);
  assert.equal(tabStopIndex([{ disabled: true }, { disabled: true }], 0), -1);
});

// --- alcance del Paso A -------------------------------------------------------------------------------------------------

test("alcance: el editor de formulas no usa loaders ni el control segmentado; la edicion y la eliminacion usan los loaders reales (Paso F)", () => {
  assert.doesNotMatch(source("components/CalculatedFormulaEditor.tsx"), /AutoInsightsLoader|LoadingButton|SegmentedControl/);
  assert.match(source("components/EditCatalogFieldForm.tsx"), /<LoadingButton type="submit" icon=\{<Save className="h-4 w-4" aria-hidden="true" \/>\} loading=\{saving\} loadingLabel="Guardando cambios\.\.\."/);
  assert.match(source("components/EditCatalogFieldForm.tsx"), /<LoadingOverlay active=\{saving\} label="Guardando cambios\.\.\."/);
  assert.match(source("components/DeleteCatalogFieldButton.tsx"), /loadingLabel="Eliminando campo\.\.\."/);
  assert.doesNotMatch(source("components/EditCatalogFieldForm.tsx"), /SegmentedControl/, "no se cambia de naturaleza al editar");
});
