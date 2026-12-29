// AI-DS-V1-MIGRATION-PHASE-3-FIX-1 (`npm test`): el progreso y el error de las acciones de fila sin diálogo (Rechazar, Reactivar…) dentro de un RowActionsMenu siguen VISIBLES con el menú cerrado.
//
// Causa raíz de F1: esas acciones dibujaban su `<p role="alert">` y su texto de progreso dentro del panel del menú, que se oculta (`hidden`) al cerrarse; un fallo de la API quedaba silencioso.
// Corrección: el estado se publica en `lib/rowActionFeedback` (clave = acción + entidad) y `RowMenuFeedback` lo dibuja en un contenedor FUERA del panel, junto al disparador ⋮.
//
// Evidencia: UNIT TEST de comportamiento sobre el almacén y el publicador reales (secuencias pendiente → error → reintento → éxito, sin pisarse entre la tarjeta móvil y la tabla), render estático de
// la estructura y guardas sobre el código fuente. LIMITACIÓN DOCUMENTADA: el repositorio no tiene entorno DOM (ni jsdom ni react-testing-library; no se agregan dependencias), así que el montaje
// real de los componentes con clics y respuestas simuladas se verificó en un arnés local temporal en el navegador (ver el .md operativo), no en `npm test`.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

process.env.NEXT_PUBLIC_FIREBASE_API_KEY ||= "test-api-key";
process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ||= "test-project";

const { createRowFeedbackPublisher, getRowActionFeedback, setRowActionFeedback } = await loadTsx("@/lib/rowActionFeedback");
const { default: RowActionsMenu, RowMenuItem } = await loadTsx("@/components/ui/RowActionsMenu");
const { RowMenuFeedbackMessages } = await loadTsx("@/components/ui/RowMenuFeedback");

const source = (file) => readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");
const html = (element) => renderToStaticMarkup(element);

const REACTIVATE = "vendor-status:cat-1:reg-1";
const REJECT = "deletion-request:cat-1";

function reset(...keys) {
  for (const key of keys) {
    setRowActionFeedback(key, { pending: null, error: null });
  }
}

test("Reactivar: abrir el menú, ejecutar, cerrarlo → el progreso sigue visible; falla → el error sigue visible; reintento y éxito", () => {
  reset(REACTIVATE);
  const table = createRowFeedbackPublisher(REACTIVATE);

  // 1) El usuario elige «Reactivar» (el menú se cierra al elegir): la operación arranca y se publica el progreso.
  table.update("Reactivando...", null);
  assert.deepEqual(getRowActionFeedback(REACTIVATE), { pending: "Reactivando...", error: null });

  // 2) La API rechaza: el progreso se quita y el mensaje queda publicado (independiente del estado abierto/cerrado del menú: vive fuera del panel).
  table.update(null, "No se pudo actualizar el estado");
  assert.deepEqual(getRowActionFeedback(REACTIVATE), { pending: null, error: "No se pudo actualizar el estado" });

  // 3) Reintento (la acción sigue habilitada tras el error, como antes): el error previo se reemplaza por el progreso.
  table.update("Reactivando...", null);
  assert.deepEqual(getRowActionFeedback(REACTIVATE), { pending: "Reactivando...", error: null });

  // 4) Éxito: no queda ni progreso ni error (la lista se recarga con el estado nuevo).
  table.update(null, null);
  assert.deepEqual(getRowActionFeedback(REACTIVATE), { pending: null, error: null });
});

test("Rechazar: el mismo ciclo con la clave de la solicitud; un fallo no se pierde al cerrar y reabrir el menú", () => {
  reset(REJECT);
  const publisher = createRowFeedbackPublisher(REJECT);

  publisher.update("Rechazando...", null);
  assert.equal(getRowActionFeedback(REJECT).pending, "Rechazando...");

  publisher.update(null, "No se pudo rechazar la solicitud");

  // Cerrar y reabrir el menú no toca el almacén: el mensaje persiste hasta el siguiente intento.
  for (let i = 0; i < 3; i += 1) {
    assert.equal(getRowActionFeedback(REJECT).error, "No se pudo rechazar la solicitud");
  }

  publisher.update("Rechazando...", null);
  publisher.update(null, null);
  assert.deepEqual(getRowActionFeedback(REJECT), { pending: null, error: null });
});

test("sin ejecuciones duplicadas: mientras hay progreso publicado, la variante hermana ve la operación en curso y se bloquea", () => {
  reset(REACTIVATE);
  const blocked = (key) => Boolean(getRowActionFeedback(key).pending);      // lo que usan los componentes: `disabled={working || Boolean(shared.pending)}`

  assert.equal(blocked(REACTIVATE), false);

  createRowFeedbackPublisher(REACTIVATE).update("Reactivando...", null);
  assert.equal(blocked(REACTIVATE), true, "la otra instancia (tarjeta o tabla) no puede lanzar una segunda petición");
  assert.equal(blocked("vendor-status:cat-1:reg-2"), false, "otra fila no se bloquea");

  createRowFeedbackPublisher(REACTIVATE).update(null, null);
});

test("tarjeta móvil y tabla: la instancia oculta (que nunca actuó) no borra ni pisa el estado de la que ejecutó la acción", () => {
  reset(REACTIVATE);
  const acting = createRowFeedbackPublisher(REACTIVATE);
  const hidden = createRowFeedbackPublisher(REACTIVATE);

  acting.update(null, "No se pudo actualizar el estado");

  hidden.update(null, null);               // se monta/renderiza sin estado propio
  hidden.update(null, null);
  assert.equal(getRowActionFeedback(REACTIVATE).error, "No se pudo actualizar el estado");

  hidden.dispose();                        // se desmonta sin haber publicado nada
  assert.equal(getRowActionFeedback(REACTIVATE).error, "No se pudo actualizar el estado");

  acting.dispose();                        // la fila que actuó desaparece (recarga): el mensaje no queda huérfano
  assert.deepEqual(getRowActionFeedback(REACTIVATE), { pending: null, error: null });
});

test("el estado es por entidad: el error de una fila no aparece en otra", () => {
  reset(REACTIVATE, "vendor-status:cat-1:reg-2");

  createRowFeedbackPublisher(REACTIVATE).update(null, "error de la fila 1");

  assert.equal(getRowActionFeedback("vendor-status:cat-1:reg-2").error, null);
  assert.equal(getRowActionFeedback(REACTIVATE).error, "error de la fila 1");

  reset(REACTIVATE);
});

test("publicar el mismo valor no emite cambios (sin renders ni peticiones de más) y el almacén notifica solo cuando cambia", () => {
  reset(REACTIVATE);
  const publisher = createRowFeedbackPublisher(REACTIVATE);
  const first = (publisher.update("Reactivando...", null), getRowActionFeedback(REACTIVATE));

  publisher.update("Reactivando...", null);
  assert.equal(getRowActionFeedback(REACTIVATE), first, "mismo objeto: no se republicó");

  publisher.update(null, null);
});

test("presentación: el progreso es role=status (polite) y el error role=alert; vacío no dibuja nada; el texto del error es el mensaje recibido", () => {
  assert.equal(html(createElement(RowMenuFeedbackMessages, { pending: null, error: null })), "");

  const pending = html(createElement(RowMenuFeedbackMessages, { pending: "Reactivando...", error: null }));

  assert.match(pending, /<p role="status" aria-live="polite"[^>]*>Reactivando\.\.\.<\/p>/);
  assert.doesNotMatch(pending, /role="alert"/);

  const failed = html(createElement(RowMenuFeedbackMessages, { pending: null, error: "No se pudo rechazar la solicitud" }));

  assert.match(failed, /<p role="alert"[^>]*text-danger[^>]*>No se pudo rechazar la solicitud<\/p>/);
  assert.doesNotMatch(failed, /role="status"/);
});

test("estructura: RowActionsMenu reserva el contenedor de retroalimentación FUERA del panel role=menu (que se oculta al cerrarse)", () => {
  const markup = html(createElement(RowActionsMenu, { label: "Acciones de X" }, createElement(RowMenuItem, null, "Reactivar")));
  const panelStart = markup.indexOf('role="menu"');
  const panelEnd = markup.indexOf("</div>", panelStart);

  assert.ok(panelStart > 0);
  assert.match(markup.slice(panelStart, panelEnd), /hidden=""/, "el panel está oculto con el menú cerrado");
  // Tras el panel hay un contenedor hermano vacío (el host): no está dentro del panel y no es `hidden`.
  assert.match(markup.slice(panelEnd), /^<\/div><div><\/div><\/div>$/);
});

test("las acciones en menú publican su estado y NUNCA dibujan el aviso dentro del panel; fuera de un menú conservan su comportamiento", () => {
  const cases = [
    ["components/VendorStatusToggle.tsx", "vendor-status:"],
    ["components/DeletionRequestControls.tsx", "deletion-request:"],
    ["components/DeactivateCatalogButton.tsx", "deactivate:"],
    ["components/DeleteRecordButton.tsx", "delete-record:"],
    ["components/DeleteCatalogFieldButton.tsx", "delete-field:"],
  ];

  for (const [file, key] of cases) {
    const code = source(file);

    assert.match(code, /usePublishRowActionFeedback\(/, `${file} publica su estado`);
    assert.match(code, /<RowMenuFeedback feedbackKey=/, `${file} dibuja el aviso fuera del panel`);
    assert.ok(code.includes(key), `${file} usa una clave por entidad`);
    if (file.endsWith("VendorStatusToggle.tsx")) {
      // La rama de menú sale con su propio `return`: en ella no hay ningún aviso en línea.
      const menuBranch = code.slice(code.indexOf("if (asMenuItem) {"), code.indexOf("if (!estatus) {"));

      assert.doesNotMatch(menuBranch, /role="alert"/, `${file}: aviso dentro del panel del menú`);
      continue;
    }

    // Cada `<p role="alert">` en línea que queda es exclusivo del modo sin menú (`!asMenuItem`).
    for (const match of code.matchAll(/<p role="alert"/g)) {
      assert.match(code.slice(Math.max(0, match.index - 200), match.index), /!asMenuItem/, `${file}: aviso en línea fuera del modo menú`);
    }
  }
});

test("Rechazar y Reactivar: progreso («Rechazando...»/«Reactivando...») y error se publican; la guarda de doble envío y los ítems deshabilitados se conservan", () => {
  const requests = source("components/DeletionRequestControls.tsx");
  const vendor = source("components/VendorStatusToggle.tsx");

  assert.match(requests, /usePublishRowActionFeedback\(feedbackKey, asMenuItem, active === "reject" \? LABEL_REJECTING : null, inlineError\)/);
  assert.match(requests, /<RowMenuItem icon=\{X\} disabled=\{menuBusy\} onSelect=\{\(\) => void handleReject\(\)\}>/);
  assert.match(requests, /const menuBusy = working \|\| Boolean\(shared\.pending\) \|\| locked \|\| deleting;/);
  assert.match(vendor, /saving && !estatus \? "Reactivando\.\.\." : null/);
  assert.match(vendor, /const menuBusy = saving \|\| Boolean\(shared\.pending\) \|\| locked;/);
  assert.match(vendor, /if \(!submitGuard\.tryStart\(\)\)/);                 // la guarda de doble envío sigue siendo la misma
  assert.match(requests, /useGuardedAction\(\)/);
});

test("alcance de F1: mismas llamadas, métodos y permisos; sin Toast, Tooltip ni sistema global; el menú conserva la guarda de Escape/foco", () => {
  for (const file of ["components/VendorStatusToggle.tsx", "components/DeletionRequestControls.tsx"]) {
    const code = source(file);

    assert.match(code, /authFetch\(/);
    assert.doesNotMatch(code, /Toast|Tooltip|SystemState|Skeleton/);
  }

  assert.match(source("components/VendorStatusToggle.tsx"), /method: "PUT"/);
  assert.match(source("components/DeletionRequestControls.tsx"), /\{ method: "DELETE" \}/);

  const menu = source("components/ui/RowActionsMenu.tsx");

  assert.match(menu, /if \(!panelRef\.current\?\.contains\(event\.target as Node\)\)/);       // corrección anterior de Escape/foco intacta
  assert.doesNotMatch(menu, /createPortal/);                                                    // el menú sigue sin portal genérico (Fase 5)
  assert.doesNotMatch(source("lib/rowActionFeedback.ts"), /fetch|localStorage|sessionStorage|document\.|window\./);
});
