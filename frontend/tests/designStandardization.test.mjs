// UI-DESIGN-STANDARDIZATION: un unico patron de aviso (Alert) y de acciones de fila, sin cajas hechas a mano ni estilos en linea (`npm test`).
// Evidencia: UNIT TEST (render estatico y guardas sobre el codigo fuente). Solo presentacion: ninguna logica de negocio cambia.
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { btnIconDanger, btnPrimary, btnRowDanger, btnRowPrimary, btnRowSuccess, btnSecondary } from "../src/components/ui/buttons.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const { default: Alert } = await loadTsx("@/components/ui/Alert");

const SRC = fileURLToPath(new URL("../src/", import.meta.url));

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);

    return statSync(full).isDirectory() ? walk(full) : [full];
  });
}

const tsxFiles = walk(SRC).filter((file) => file.endsWith(".tsx"));
const read = (file) => readFileSync(file, "utf8").replace(/\r\n/g, "\n");

const render = (props, children = "Texto") => renderToStaticMarkup(createElement(Alert, props, children));

test("Alert: un tono por intencion con tokens de la paleta (borde, fondo suave y texto) e icono Lucide aria-hidden", () => {
  const expected = {
    info: /border-info-border bg-info-soft text-info/,
    success: /border-success-border bg-success-soft text-success/,
    warning: /border-warning-border bg-warning-soft text-warning/,
    danger: /border-danger-border bg-danger-soft text-danger/,
  };

  for (const [tone, pattern] of Object.entries(expected)) {
    const html = render({ tone });

    assert.match(html, pattern, tone);
    assert.match(html, /<svg[^>]*aria-hidden="true"/, `${tone}: icono decorativo`);
    assert.match(html, /rounded-lg border p-3 text-sm/, `${tone}: forma unica`);
  }
});

test("Alert: el error se anuncia (role=alert) y el resto es status; el rol se puede ajustar", () => {
  assert.match(render({ tone: "danger" }), /role="alert"/);

  for (const tone of ["info", "success", "warning"]) {
    assert.match(render({ tone }), /role="status"/, tone);
  }

  assert.match(render({ tone: "warning", role: "alert" }), /role="alert"/);
  assert.match(render({ tone: "warning", role: "note" }), /role="note"/);
});

test("Alert: titulo, contenido, acciones y atributos data-* pasan al DOM; sin estilos en linea", () => {
  const html = renderToStaticMarkup(
    createElement(Alert, { tone: "danger", title: "Titulo", actions: createElement("button", { type: "button" }, "Reintentar"), "data-prueba": true, className: "mt-2" }, createElement("p", null, "Detalle")),
  );

  assert.match(html, /<p class="font-medium">Titulo<\/p>/);
  assert.match(html, /<p>Detalle<\/p>/);
  assert.match(html, /<button type="button">Reintentar<\/button>/);
  assert.match(html, /data-prueba="true"/);
  assert.match(html, /class="[^"]*\bmt-2\b/);
  assert.doesNotMatch(html, /style=/);
});

test("Alert: sin acciones ni titulo no dibuja contenedores vacios", () => {
  const html = render({ tone: "info" });

  assert.doesNotMatch(html, /font-medium/);
  assert.equal((html.match(/<div/g) ?? []).length, 2);          // raiz + contenido (sin bloque de acciones)
});

test("ya no quedan cajas de aviso hechas a mano: toda caja con fondo danger/warning/success-soft y borde vive en Alert, Badge o la proteccion de campos", () => {
  const allowed = new Set(["components/ui/Alert.tsx", "components/ui/Badge.tsx"]);
  const offenders = [];

  for (const file of tsxFiles) {
    const relative = path.relative(SRC, file).split(path.sep).join("/");

    if (allowed.has(relative)) {
      continue;
    }

    read(file).split("\n").forEach((line, index) => {
      if (/rounded-(lg|md) border [^"`]*bg-(danger|warning|success)-soft/.test(line) || /border-(danger|warning|success)\/\d+/.test(line)) {
        offenders.push(`${relative}:${index + 1}`);
      }
    });
  }

  // El badge de campo protegido es una etiqueta (pildora), no un aviso en bloque.
  assert.deepEqual(offenders, []);
});

test("ningun aviso usa colores con opacidad (border-danger/30...): solo los tokens -border del sistema, que tienen modo oscuro", () => {
  for (const file of tsxFiles) {
    assert.doesNotMatch(read(file), /border-(danger|warning|success)\/\d+/, path.relative(SRC, file));
  }
});

test("estilos en linea: solo los dos de posicionamiento dinamico de menus flotantes; ningun componente estandarizado los usa", () => {
  const withInline = tsxFiles.filter((file) => /style=\{\{|style="/.test(read(file))).map((file) => path.relative(SRC, file).split(path.sep).join("/")).sort();

  assert.deepEqual(withInline, ["components/ColumnHeaderFilter.tsx", "components/ExportButton.tsx"]);

  for (const name of ["Alert", "Badge", "EmptyState", "Modal", "ConfirmDialog", "LoadingButton", "FormField", "SectionCard", "PageHeader"]) {
    assert.doesNotMatch(read(path.join(SRC, `components/ui/${name}.tsx`)), /style=/, name);
  }
});

test("botones: cada intencion tiene una sola variante y las acciones de fila usan las compartidas (sin cadenas repetidas)", () => {
  for (const variant of [btnPrimary, btnSecondary, btnIconDanger, btnRowPrimary, btnRowSuccess, btnRowDanger]) {
    assert.match(variant, /disabled:/, "estado deshabilitado definido");
    assert.doesNotMatch(variant, /style=|#[0-9a-fA-F]{3,6}\b/);
  }

  assert.match(btnRowPrimary, /text-primary hover:border-primary-soft-border hover:bg-primary-soft/);
  assert.match(btnRowSuccess, /text-success hover:border-success-border hover:bg-success-soft/);
  assert.match(btnRowDanger, /text-danger hover:border-danger-border hover:bg-danger-soft/);

  for (const file of tsxFiles) {
    assert.doesNotMatch(read(file), /inline-flex h-8 [^"`]*rounded-lg border border-line px-2 text-xs font-semibold/, path.relative(SRC, file));
  }
});

test("el aviso de creacion BUSY y los de tabla/dataset/historial ya usan Alert", () => {
  for (const name of ["CatalogCreationBusyNotice", "CatalogDatasetSelector", "TableSyncGuard", "EntityHistoryDrawer", "CatalogFieldsTable", "NewCatalogFieldForm", "NewCatalogForm"]) {
    assert.match(read(path.join(SRC, `components/${name}.tsx`)), /import Alert from "@\/components\/ui\/Alert"/, name);
  }
});

// --- iconos duplicados (correccion previa al release) --------------------------------------------------------------------------------

const { FieldProtectionNotice } = await loadTsx("@/components/ui/FieldProtection");

test("Alert: un aviso muestra siempre UN solo icono; `icon` sustituye al del tono (nunca se suma)", async () => {
  const { Lock } = await import("lucide-react");

  const byTone = render({ tone: "warning" });
  const withIcon = renderToStaticMarkup(createElement(Alert, { tone: "warning", icon: Lock }, "Texto"));

  assert.equal((byTone.match(/<svg/g) ?? []).length, 1);
  assert.equal((withIcon.match(/<svg/g) ?? []).length, 1);
  assert.match(withIcon, /lucide-lock/);
  assert.doesNotMatch(withIcon, /lucide-triangle-alert/);
  assert.match(byTone, /lucide-triangle-alert/);
});

test("FieldProtectionNotice usa Alert con el candado como UNICO icono, conserva titulo, rol y textos", () => {
  const html = renderToStaticMarkup(createElement(FieldProtectionNotice, { protection: { reason: "objective_required_field", message: "Es requerido por el catalogo.", requiredType: "STRING" } }));

  assert.equal((html.match(/<svg/g) ?? []).length, 1);
  assert.match(html, /lucide-lock/);
  assert.match(html, /role="note"/);
  assert.match(html, /border-warning-border bg-warning-soft text-warning/);
  assert.match(html, /Campo protegido: no se puede eliminar\./);
  assert.match(html, /Es requerido por el catalogo\./);
  assert.match(html, /Tipo requerido: /);
});

test("ningun Alert contiene su propio icono Lucide dentro del contenido (el tono o `icon` ya lo aportan)", () => {
  const offenders = tsxFiles.filter((file) => /<Alert\b[^>]*>\s*<[A-Z][A-Za-z0-9]*\s+className="[^"]*\bh-[34]\b[^"]*\bw-[34]\b/.test(read(file))).map((file) => path.relative(SRC, file).split(path.sep).join("/"));

  assert.deepEqual(offenders, []);

  // Los tres casos del preflight, uno por uno.
  const deletion = read(path.join(SRC, "components/DeletionRequestControls.tsx"));
  const vigencia = read(path.join(SRC, "components/VigenciaConfigPanel.tsx"));

  assert.doesNotMatch(deletion, /AlertTriangle/);
  assert.match(deletion, /<Alert tone="warning">\s*<span>/);
  assert.match(vigencia, /<Alert tone="warning" role="note" icon=\{Lock\} data-config-locked>\s*<p>\{MSG_CONFIG_IMMUTABLE\}<\/p>/);
  assert.match(read(path.join(SRC, "components/ui/FieldProtection.tsx")), /<Alert tone="warning" role="note" icon=\{Lock\} title=/);
});
