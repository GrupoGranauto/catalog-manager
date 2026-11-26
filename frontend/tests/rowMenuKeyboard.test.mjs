// FIX-4 (H1 ROW-MENU-KEYBOARD-DISMISS): apertura, cierre y foco del menú de fila.
//
// Alcance de estas pruebas (el proyecto no tiene entorno DOM):
//   - [unidad]  las decisiones de teclado y clic de `lib/rowMenuKeys`, que es el módulo real que usa `RowActionsMenu`;
//   - [código]  guardas sobre el texto del componente: comprueban el cableado, NO son pruebas de interacción.
// La interacción real (foco, orden de Tab, clic fuera, varios menús) se verificó a mano en un arnés de navegador temporal con el componente real.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { panelKeyIntent, triggerClickIntent, triggerKeyIntent } from "../src/lib/rowMenuKeys.ts";

const SOURCE = readFileSync(fileURLToPath(new URL("../src/components/ui/RowActionsMenu.tsx", import.meta.url)), "utf8").replace(/\r\n/g, "\n");
const closed = { open: false, repeat: false };
const opened = { open: true, repeat: false };

function block(from, to) {
  const start = SOURCE.indexOf(from);
  const end = SOURCE.indexOf(to, start + from.length);

  assert.ok(start >= 0 && end > start, `no se encontró el bloque ${from}`);

  return SOURCE.slice(start, end);
}

test("[unidad] clic con puntero abre sin mover el foco al menú; volver a activar el disparador lo cierra", () => {
  assert.equal(triggerClickIntent(false, 1), "open");
  assert.equal(triggerClickIntent(false, 2), "open");
  assert.equal(triggerClickIntent(true, 1), "dismiss");
  assert.equal(triggerClickIntent(true, 0), "dismiss");
});

test("[unidad] Enter y Espacio (clic sin puntero, detail 0) abren y enfocan el primer ítem", () => {
  assert.equal(triggerClickIntent(false, 0), "open-focus-first");

  // El keydown no se intercepta: el navegador produce el click (una sola apertura, sin doble disparo).
  for (const key of ["Enter", " "]) {
    assert.equal(triggerKeyIntent(key, closed), null, key);
    assert.equal(triggerKeyIntent(key, opened), null, key);
  }
});

test("[unidad] Escape cierra desde el disparador solo si el menú está abierto, y desde los ítems", () => {
  assert.equal(triggerKeyIntent("Escape", opened), "dismiss");
  assert.equal(triggerKeyIntent("Escape", closed), null, "cerrado no se consume Escape (lo recibe quien envuelva la tabla)");
  assert.equal(panelKeyIntent("Escape", { repeat: false }), "dismiss");
});

test("[unidad] Tab (y Shift+Tab, misma tecla) cierra desde el disparador y desde los ítems; con el menú cerrado no se interviene", () => {
  assert.equal(triggerKeyIntent("Tab", opened), "leave");
  assert.equal(triggerKeyIntent("Tab", closed), null);
  assert.equal(panelKeyIntent("Tab", { repeat: false }), "leave");
});

test("[unidad] las flechas conservan su comportamiento en el disparador y en el panel", () => {
  for (const state of [closed, opened]) {
    assert.equal(triggerKeyIntent("ArrowDown", state), "open-first");
    assert.equal(triggerKeyIntent("ArrowUp", state), "open-last");
  }

  assert.deepEqual(
    ["ArrowDown", "ArrowUp", "Home", "End"].map((key) => panelKeyIntent(key, { repeat: false })),
    ["next", "previous", "first", "last"]
  );
});

test("[unidad] una tecla de activación mantenida no activa nada, ni en el disparador ni sobre un ítem", () => {
  for (const key of ["Enter", " "]) {
    assert.equal(triggerKeyIntent(key, { open: false, repeat: true }), "ignore-repeat", key);
    assert.equal(triggerKeyIntent(key, { open: true, repeat: true }), "ignore-repeat", key);
    assert.equal(panelKeyIntent(key, { repeat: true }), "ignore-repeat", key);
    assert.equal(panelKeyIntent(key, { repeat: false }), null, "una pulsación normal sí activa el ítem (comportamiento nativo)");
  }
});

test("[unidad] las demás teclas no se interceptan", () => {
  for (const key of ["a", "ArrowLeft", "ArrowRight", "Shift", "PageDown"]) {
    assert.equal(triggerKeyIntent(key, opened), null, key);
    assert.equal(panelKeyIntent(key, { repeat: false }), null, key);
  }
});

test("[código] Tab no anula la tecla (navegación natural); Escape y la repetición sí, y Escape devuelve el foco", () => {
  for (const [from, to] of [["function handleTriggerKeyDown", "function handlePanelKeyDown"], ["function handlePanelKeyDown", "return (\n    <MenuContext.Provider"]]) {
    const handler = block(from, to);
    const leave = handler.slice(handler.indexOf('case "leave":'), handler.indexOf("break;", handler.indexOf('case "leave":')));

    assert.ok(leave.includes("close();") && !leave.includes("preventDefault") && !leave.includes("focus"), from);
    assert.match(handler, /case "dismiss":\s+event\.preventDefault\(\);\s+event\.stopPropagation\(\);\s+close\(true\);/);
    assert.match(handler, /case "ignore-repeat":\s+event\.preventDefault\(\);/);
  }
});

test("[código] el clic enfoca el disparador antes de abrir y no ejecuta ninguna acción", () => {
  const handler = block("function handleTriggerClick", "function handleTriggerKeyDown");

  assert.ok(handler.indexOf("focus({ preventScroll: true })") < handler.indexOf("openMenu("));
  assert.ok(!/onSelect|\.click\(\)/.test(handler));
  assert.ok(SOURCE.includes("onClick={handleTriggerClick}") && SOURCE.includes("onKeyDown={handleTriggerKeyDown}"));
});

test("[código] clic o foco fuera cierran, solo mientras está abierto (abrir otro menú cierra este)", () => {
  const effect = block("useEffect(() => {\n    if (!open) {", "}, [open]);");

  for (const type of ["pointerdown", "focusin"]) {
    assert.ok(effect.includes(`document.addEventListener("${type}", handleOutside)`), type);
    assert.ok(effect.includes(`document.removeEventListener("${type}", handleOutside)`), type);
  }

  assert.equal(SOURCE.match(/addEventListener\(/g).length, 4, "no hay otros listeners (ni permanentes)");
});

test("[código] los ítems deshabilitados quedan fuera del recorrido de foco", () => {
  assert.ok(SOURCE.includes(`'[role="menuitem"]:not([disabled]):not([aria-disabled="true"])'`));
});
