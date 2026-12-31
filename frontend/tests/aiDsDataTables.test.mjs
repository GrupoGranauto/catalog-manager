// AI-DS-V1-MIGRATION-PHASE-3-DATA-TABLES-FILTERS-PAGINATION (`npm test`): tablas, filtros, menú de acciones por fila, paginación y patrón móvil siguen el AI DS v1.0 vigente
// (GrupoGranauto/autoinsights-design-system @ e4f0568). Evidencia: UNIT TEST (render estático, funciones puras y guardas sobre el código fuente). Solo presentación y estructura: rutas, permisos,
// llamadas al backend, diálogos de confirmación, CSP y z-index global no cambian.
//
// Decisiones del Owner: D-P3-1 «Nuevo registro» en el PageHeader (el estado vacío conserva su CTA sin duplicarla); D-P3-2 «Nuevo catálogo» en el PageHeader de la organización; D-P3-3 tarjetas
// < 768 px (también Accesos); D-P3-4 `RowActionsMenu` local mínimo (la generalización de Menu/Popover es de la Fase 5). SIN ordenamiento, SIN selección masiva, SIN selector de filas.
import { Trash2 } from "lucide-react";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { panelKeyIntent } from "../src/lib/rowMenuKeys.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

// FilterBar/RowActionsMenu no arrastran Firebase, pero PageHeader (usado por algunas guardas) sí: configuración ficticia solo para estas pruebas.
process.env.NEXT_PUBLIC_FIREBASE_API_KEY ||= "test-api-key";
process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ||= "test-project";

const { pageItems, rangeLabel } = await loadTsx("@/lib/pagination");
const { alignmentOfType, cellAlignClass, headerAlignClass, isNumericType } = await loadTsx("@/lib/tableAlign");
const { filterChipLabel } = await loadTsx("@/lib/columnFilters");
const tableStyles = await loadTsx("@/components/ui/table");
const { default: Pagination } = await loadTsx("@/components/ui/Pagination");
const { default: TableFooter } = await loadTsx("@/components/ui/TableFooter");
const { default: SearchInput } = await loadTsx("@/components/ui/SearchInput");
const { default: FilterBar } = await loadTsx("@/components/ui/FilterBar");
const { default: RowActionsMenu, RowActionButtons, RowMenuItem, RowMenuLink, RowMenuNote, RowMenuSeparator } = await loadTsx("@/components/ui/RowActionsMenu");

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (file) => read(new URL(`../src/${file}`, import.meta.url));
const html = (element) => renderToStaticMarkup(element);
const count = (text, needle) => text.split(needle).length - 1;

const ORG_PAGE = "app/organizations/[organizationId]/page.tsx";
const INACTIVE_PAGE = "app/organizations/[organizationId]/catalogs/inactive/page.tsx";
const CATALOG_PAGE = "app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx";
const ROLES_PAGE = "app/organizations/[organizationId]/roles/page.tsx";
const TABLE_FILES = [
  "components/OrganizationsGrid.tsx",
  ORG_PAGE,
  INACTIVE_PAGE,
  "components/access/DeletionRequestsList.tsx",
  ROLES_PAGE,
  "components/access/AccessManager.tsx",
  "components/AuditLog.tsx",
  "components/CatalogFieldsTable.tsx",
  "components/RecordsTable.tsx",
];

// --- DataTable base ---------------------------------------------------------------------------------------------------------------------------

test("base de tabla: medidas por tokens (encabezado 40 px, fila 48 px), sin colores literales ni cuadricula vertical", () => {
  assert.match(tableStyles.thClass, /h-\(--ai-table-header-height\)/);
  assert.match(tableStyles.tdClass, /h-\(--ai-row-default\)/);
  assert.match(tableStyles.thClass, /bg-table-head/);
  assert.match(tableStyles.thClass, /text-xs font-semibold uppercase tracking-wide text-secondary/);
  assert.match(tableStyles.trClass, /hover:bg-hover/);
  assert.match(tableStyles.tbodyClass, /last-child>td\]:border-b-0/);

  const code = source("components/ui/table.ts");

  assert.doesNotMatch(code, /#[0-9a-fA-F]{3,8}\b|\b(?:bg|text|border)-(?:white|black|gray|slate)-?\d*\b|border-r|divide-x/);
});

test("variante compacta OPT-IN: encabezado 36 px y filas 36 px a 13 px; la estándar no cambia", () => {
  assert.match(tableStyles.thCompactClass, /h-\(--ai-table-header-height-compact\)/);
  assert.match(tableStyles.tdCompactClass, /h-\(--ai-row-compact\)/);
  assert.match(tableStyles.tableCompactClass, /text-\[13px\]/);
  assert.doesNotMatch(tableStyles.tableClass, /13px/);
  assert.doesNotMatch(tableStyles.tdClass, /row-compact/);

  const css = source("app/globals.css");

  assert.match(css, /--ai-table-header-height: 40px;/);
  assert.match(css, /--ai-table-header-height-compact: 36px;/);
  assert.match(css, /--ai-row-default: 48px;/);
  assert.match(css, /--ai-row-compact: 36px;/);
  assert.match(css, /--ai-row-comfortable: 56px;/);
});

test("prioridad de columnas: las de prioridad baja desde `lg`, las medias desde `md`", () => {
  assert.equal(tableStyles.priorityLowClass, "hidden lg:table-cell");
  assert.equal(tableStyles.priorityMediumClass, "hidden md:table-cell");
  assert.equal(tableStyles.numClass, "text-right tabular-nums");
});

test("alineación por tipo de campo: números a la derecha con cifras tabulares, fechas con cifras tabulares a la izquierda, texto a la izquierda", () => {
  for (const tipo of ["INT64", "NUMERIC", "int64"]) {
    assert.equal(isNumericType(tipo), true, tipo);
    assert.equal(alignmentOfType(tipo), "end");
    assert.equal(cellAlignClass(tipo), "text-right tabular-nums");
    assert.equal(headerAlignClass(tipo), "text-right");
  }

  for (const tipo of ["DATE", "DATETIME", "TIMESTAMP"]) {
    assert.equal(alignmentOfType(tipo), "start");
    assert.equal(cellAlignClass(tipo), "tabular-nums");
    assert.equal(headerAlignClass(tipo), "");
  }

  for (const tipo of ["STRING", "BOOL", "IMAGEN"]) {
    assert.equal(alignmentOfType(tipo), "start");
    assert.equal(cellAlignClass(tipo), "");
  }

  const records = source("components/RecordsTable.tsx");

  assert.match(records, /\$\{cellAlignClass\(field\.tipo\)\}/);
  assert.match(records, /\$\{headerAlignClass\(field\.tipo\)\}/);                                     // por metadata (tipo), no por columnas específicas
});

test("semántica de tabla: todo <th> con scope=\"col\" y toda tabla de datos con nombre accesible", () => {
  for (const file of TABLE_FILES) {
    const code = source(file);

    assert.doesNotMatch(code, /<th className=/, `${file}: <th> sin scope`);
    if (file === "components/OrganizationsGrid.tsx") {
      assert.match(code, /<ul id="organizaciones" aria-label="Organizaciones"/, `${file}: lista de tarjetas sin nombre accesible`);        // tarjetas, no tabla
      continue;
    }

    assert.ok(count(code, "<th ") >= 1, file);
    assert.match(code, /<table className=\{tableClass\} aria-label="[^"]+">/, `${file}: tabla sin aria-label`);
  }
});

test("sin selección masiva; el ordenamiento solo existe en la lista de registros (pedido del Owner)", () => {
  for (const file of TABLE_FILES) {
    const code = source(file);

    assert.doesNotMatch(code, /sortable|type="checkbox"/, file);

    if (!file.endsWith("RecordsTable.tsx")) {
      assert.doesNotMatch(code, /aria-sort|onSort/, file);
    }
  }
});

// --- RowActionsMenu ---------------------------------------------------------------------------------------------------------------------------

test("RowActionsMenu: disparador con aria-haspopup, aria-expanded y nombre de la fila; panel role=menu oculto con ítems menuitem", () => {
  const markup = html(
    createElement(
      RowActionsMenu,
      { label: "Acciones de Granauto" },
      createElement(RowMenuLink, { href: "/x/edit" }, "Editar"),
      createElement(RowMenuSeparator),
      createElement(RowMenuItem, { danger: true }, "Eliminar"),
    ),
  );

  assert.match(markup, /<button[^>]*aria-haspopup="menu"[^>]*aria-expanded="false"[^>]*aria-label="Acciones de Granauto"/);
  assert.match(markup, /<div[^>]*role="menu"[^>]*aria-label="Acciones de Granauto"[^>]*hidden=""/);
  assert.equal(count(markup, 'role="menuitem"'), 2);
  assert.match(markup, /role="separator"/);
  assert.doesNotMatch(markup, /style=/, "cerrado no lleva posición en línea");

  const items = [...markup.matchAll(/<(?:a|button)[^>]*role="menuitem"[^>]*>/g)].map((match) => match[0]);

  assert.ok(items.every((item) => /tabindex="-1"/.test(item)), "ítems fuera del orden de tabulación (flechas)");
});

test("RowActionsMenu: la acción destructiva usa el color de peligro y va al final; el ítem informativo no es accionable", () => {
  const markup = html(
    createElement(
      RowActionsMenu,
      { label: "Acciones de X" },
      createElement(RowMenuItem, null, "Rechazar"),
      createElement(RowMenuSeparator),
      createElement(RowMenuItem, { danger: true }, "Aprobar borrado"),
    ),
  );

  assert.match(markup, /text-danger[^>]*>Aprobar borrado/);
  assert.ok(markup.indexOf("Rechazar") < markup.indexOf("Aprobar borrado"));
  const reject = markup.match(/<button[^>]*role="menuitem"[^>]*>[^<]*Rechazar/)[0];

  assert.doesNotMatch(reject, /text-danger/);

  const note = html(createElement(RowActionsMenu, { label: "A" }, createElement(RowMenuNote, null, "Pendiente")));

  assert.match(note, /<p[^>]*role="menuitem"[^>]*aria-disabled="true"/);
});

test("RowActionsMenu: teclado y foco (↑ ↓ Inicio Fin, Escape devuelve el foco al disparador, Tab cierra, clic fuera cierra)", () => {
  const code = source("components/ui/RowActionsMenu.tsx");

  // Las teclas se deciden en `lib/rowMenuKeys` (FIX-4): se comprueba la decisión real de cada una y que el panel atienda cada decisión.
  for (const [key, intent] of [["ArrowDown", "next"], ["ArrowUp", "previous"], ["Home", "first"], ["End", "last"], ["Escape", "dismiss"], ["Tab", "leave"]]) {
    assert.equal(panelKeyIntent(key, { repeat: false }), intent, key);
    assert.match(code, new RegExp(`case "${intent}":`), key);
  }

  assert.match(code, /switch \(panelKeyIntent\(event\.key/);
  assert.match(code, /case "dismiss":[\s\S]*?close\(true\)/);                                          // retorno de foco al disparador
  assert.match(code, /triggerRef\.current\?\.focus\(\)/);
  assert.match(code, /document\.addEventListener\("pointerdown"/);
  assert.match(code, /role="menuitem"/);
  assert.match(code, /close\(true\);\s*onSelect\?\.\(\)/);                                               // al elegir: foco al disparador y luego la acción (el diálogo recuerda ese foco)
  assert.match(code, /aria-haspopup="menu"/);
  // Las teclas de un diálogo en portal (hijo de React del panel) NO las atiende el menú: solo las nacidas dentro del panel (regresión detectada en el QA local).
  assert.match(code, /if \(!panelRef\.current\?\.contains\(event\.target as Node\)\) \{\s*return;\s*\}/);
  assert.doesNotMatch(code, /createPortal/, "generalización de Menu/Popover (portal genérico): Fase 5");
});

test("acciones por fila: cada tabla con acciones agrupa por fila con su nombre: botones visibles si hay una sola opción o es borrado; menú solo con varias", () => {
  const expectations = [
    ["components/OrganizationsGrid.tsx", /<RowActionsMenu label=\{`Acciones de \$\{organization\.nombre\}`\}>\s*<RowMenuLink href=\{`\/organizations\/\$\{organization\.organizacion_id\}\/edit`\} icon=\{Pencil\}>\s*Editar/],
    [ORG_PAGE, /<RowActionButtons label=\{`Acciones de \$\{catalog\.nombre\}`\}>\s*<DeactivateCatalogButton catalogId=\{catalog\.catalogo_id\} asMenuItem \/>/],
    [INACTIVE_PAGE, /<RowActionButtons label=\{`Acciones de \$\{catalog\.nombre\}`\}>\s*<DeletionRequestControls[\s\S]*?asMenuItem/],
    ["components/access/DeletionRequestsList.tsx", /<RowActionButtons label=\{`Acciones de \$\{request\.nombre\}`\}>\s*<DeletionRequestControls[\s\S]*?asMenuItem/],
    ["components/CatalogFieldsTable.tsx", /<RowActionButtons label=\{`Acciones de \$\{field\.nombre_campo\}`\}>\s*<DeleteCatalogFieldButton[\s\S]*?asMenuItem/],
    ["components/RecordsTable.tsx", /<StateActions label=\{`Acciones de \$\{entityLabel\(record, keyFieldNames\)\}`\}>[\s\S]*?<VendorStatusToggle[\s\S]*?asMenuItem[\s\S]*?<RowMenuSeparator \/>[\s\S]*?<DeleteRecordButton[\s\S]*?asMenuItem/],
  ];

  for (const [file, pattern] of expectations) {
    assert.match(source(file), pattern, file);
  }

  // Los componentes de acción van siempre dentro de su contenedor de fila (botones sueltos o menú), nunca sueltos en la tabla.
  const records = source("components/RecordsTable.tsx");

  assert.doesNotMatch(records, /<DeleteRecordButton\s+catalogId=\{catalogId\}\s+registroId=\{registroId\}\s*\/>/, "Eliminar registro ya no es directa");
  assert.doesNotMatch(source(ORG_PAGE), /<DeactivateCatalogButton catalogId=\{catalog\.catalogo_id\} \/>/, "Desactivar ya no es directa");
});

test("roles y usuarios conserva su ÚNICA acción (Revocar, destructiva) sin menú innecesario; Accesos conserva «Configurar» y suma el menú de desactivar y eliminar", () => {
  assert.doesNotMatch(source(ROLES_PAGE), /RowActionsMenu/);
  assert.match(source(ROLES_PAGE), /<RevokeRoleButton/);
  assert.match(source("components/access/AccessManager.tsx"), /<ConfigureLink[\s\S]*?<UserRowMenu/);
  assert.match(source("components/access/AccessManager.tsx"), /!user\.puede_reactivar && !user\.puede_desactivar && !user\.puede_eliminar/);
});

test("registros históricos: una acción directa (Nueva vigencia o Corregir), Corregir y «Dar de baja» (destructiva, al final) en el menú", () => {
  const code = source("components/RecordsTable.tsx");

  assert.match(code, /<RowMenuItem onSelect=\{\(\) => \(openEdit \? openEdit\(registroId, label\) : router\.push\(correctHref\)\)\}>\s*<Pencil[^>]*\/>\s*Corregir[\s\S]*?<RowMenuSeparator \/>\}\s*<RowMenuItem icon=\{Archive\} danger onSelect=\{\(\) => onOpen\(entidadId, label, "close"\)\}>\s*Dar de baja/);
  assert.match(code, /aria-label=\{`Nueva vigencia de \$\{label\}`\}/);
});

test("los componentes de acción conservan sus diálogos, textos y llamadas: solo cambia el disparador cuando están en un menú", () => {
  const keep = [
    ["components/DeactivateCatalogButton.tsx", ['title="Desactivar catálogo"', 'confirmLabel="Desactivar"', "method: \"DELETE\"", "/catalogs/${catalogId}`"]],
    ["components/DeleteRecordButton.tsx", ['title="Eliminar registro"', 'description="¿Seguro que deseas eliminar este registro?"', "method: \"DELETE\""]],
    ["components/DeleteCatalogFieldButton.tsx", ['title="Eliminar campo"', "submitFieldDelete"]],
    ["components/DeletionRequestControls.tsx", ['title="Solicitar borrado definitivo"', 'title="Aprobar borrado definitivo"', "Rechazar (dejar en papelera)", "/deletion-request`"]],
    ["components/VendorStatusToggle.tsx", ['FECHA_BAJA: fecha', 'method: "PUT"', "ESTATUS: true, FECHA_BAJA: null"]],
  ];

  for (const [file, needles] of keep) {
    const code = source(file);

    for (const needle of needles) {
      assert.ok(code.includes(needle), `${file}: ${needle}`);
    }

    assert.match(code, /asMenuItem\??: boolean;/, `${file}: prop asMenuItem`);
    assert.doesNotMatch(code, /is_super_admin\s*=|role\s*===/, `${file}: sin permisos nuevos`);
  }

  // La confirmación de borrado definitivo sigue exigiendo el nombre del catálogo y el permiso de SUPER_ADMIN.
  const deletion = source("components/DeletionRequestControls.tsx");

  assert.match(deletion, /confirmDisabled=\{typedName !== catalogName\}/);
  assert.match(deletion, /!appUser\?\.is_super_admin/);
});

test("Deletion requests: en el menú, Rechazar primero y Aprobar (destructiva) al final", () => {
  const code = source("components/DeletionRequestControls.tsx");
  const reject = code.indexOf("Rechazar (dejar en papelera)\n          </RowMenuItem>");
  const approve = code.indexOf("Aprobar borrado\n          </RowMenuItem>");

  assert.ok(reject > 0 && approve > reject);
  assert.match(code, /<RowMenuSeparator \/>\s*<RowMenuItem icon=\{Trash2\} danger disabled=\{menuBusy\} onSelect=\{openApprove\}>/);
});

// --- SearchInput y FilterBar ------------------------------------------------------------------------------------------------------------------

test("SearchInput: type=search, icono Lucide, 40 px y hasta 360 px; botón de limpiar solo con texto y con onClear", () => {
  const empty = html(createElement(SearchInput, { value: "", onChange: () => {}, onClear: () => {}, "aria-label": "Buscar" }));
  const filled = html(createElement(SearchInput, { value: "ana", onChange: () => {}, onClear: () => {}, "aria-label": "Buscar" }));
  const noClear = html(createElement(SearchInput, { value: "ana", onChange: () => {}, "aria-label": "Buscar" }));

  assert.match(empty, /<input[^>]*type="search"/);
  assert.match(empty, /min-h-10/);
  assert.match(empty, /max-w-90/);
  assert.match(empty, /<svg[^>]*aria-hidden="true"/);
  assert.doesNotMatch(empty, /Limpiar búsqueda/);
  assert.match(filled, /<button[^>]*aria-label="Limpiar búsqueda"/);
  assert.doesNotMatch(noClear, /Limpiar búsqueda/);

  const code = source("components/ui/SearchInput.tsx");

  assert.doesNotMatch(code, /outline-none|focus:ring/);                                               // el foco visible es el global (:focus-visible)
});

test("FilterBar: búsqueda, filtros rápidos, resumen con aria-live, un chip por filtro activo con «Quitar filtro …» y «Limpiar filtros»", () => {
  const markup = html(
    createElement(FilterBar, {
      ariaLabel: "Filtros",
      search: { value: "ana", onChange: () => {}, placeholder: "Buscar…", label: "Buscar" },
      filters: createElement("select", { "aria-label": "Estado" }),
      summary: "8 de 11 organizaciones",
      chips: [
        { id: "estado", label: "Estado: Activos", onRemove: () => {} },
        { id: "fecha", label: "Fecha: 2026-01-01 – …", onRemove: () => {} },
      ],
      onClearAll: () => {},
    }),
  );

  assert.match(markup, /role="search" aria-label="Filtros"/);
  assert.match(markup, /<input[^>]*type="search"/);
  assert.match(markup, /<p[^>]*aria-live="polite"[^>]*>8 de 11 organizaciones<\/p>/);
  assert.equal(count(markup, "<li "), 2);
  assert.match(markup, /aria-label="Quitar filtro Estado: Activos"/);
  assert.match(markup, /aria-label="Quitar filtro Fecha: 2026-01-01 – …"/);
  assert.match(markup, />Limpiar filtros<\/button>/);
  assert.match(markup, /<ul aria-label="Filtros activos"/);
});

test("FilterBar sin filtros activos no dibuja chips ni «Limpiar filtros»; sin onClearAll tampoco el botón", () => {
  const none = html(createElement(FilterBar, { ariaLabel: "F", search: { value: "", onChange: () => {}, placeholder: "p", label: "l" } }));

  assert.doesNotMatch(none, /<ul|Limpiar filtros/);

  const noReset = html(createElement(FilterBar, { ariaLabel: "F", chips: [{ id: "a", label: "A: 1", onRemove: () => {} }] }));

  assert.match(noReset, /Quitar filtro A: 1/);
  assert.doesNotMatch(noReset, /Limpiar filtros/);
});

test("texto de los chips de filtro (solo presentación; el filtro no cambia)", () => {
  assert.equal(filterChipLabel({ field: "E", values: ["a", "b"] }, "Estado", "STRING"), "Estado: 2");
  assert.equal(filterChipLabel({ field: "E", values: ["true"] }, "Activo", "BOOL"), "Activo: Sí");
  assert.equal(filterChipLabel({ field: "E", values: [""] }, "Marca", "STRING"), "Marca: (Vacíos)");
  assert.equal(filterChipLabel({ field: "M", value: "toy" }, "Marca", "STRING"), "Marca: “toy”");
  assert.equal(filterChipLabel({ field: "F", from: "2026-01-01" }, "Fecha", "DATE"), "Fecha: 2026-01-01 – …");
  assert.equal(filterChipLabel({ field: "F", from: "2026-01-01", to: "2026-02-01" }, "Fecha", "DATE"), "Fecha: 2026-01-01 – 2026-02-01");
  assert.equal(filterChipLabel({ field: "N", min: "10", max: "50" }, "Monto", "NUMERIC"), "Monto: 10 – 50");
  assert.equal(filterChipLabel({ field: "N", max: "50" }, "Monto", "NUMERIC"), "Monto: … – 50");
});

test("los filtros siguen siendo del consumidor: Registros, Auditoría y Accesos usan FilterBar con la lógica existente", () => {
  const records = source("components/RecordsTable.tsx");

  assert.match(records, /chips=\{activeFilters\.map\(/);
  assert.match(records, /onRemove: \(\) => setFilters\(filters\.filter\(\(item\) => item\.field !== filter\.field\)\)/);
  assert.match(records, /onClearAll=\{\(\) => setFilters\(\[\]\)\}/);
  assert.match(records, /debouncedSearch/);                                                           // el debounce de la búsqueda no cambia

  const audit = source("components/AuditLog.tsx");

  assert.match(audit, /<FilterBar\s+ariaLabel="Filtros de la auditoría"/);
  assert.match(audit, /onClearAll=\{clearFilters\}/);
  assert.match(audit, /const filtered = useMemo/);

  const access = source("components/access/AccessManager.tsx");

  assert.match(access, /getAccessUsers\(\{ search, estado, page \}, controller\.signal\)/);
  assert.match(access, /DEBOUNCE_MS/);
});

test("ColumnHeaderFilter: disparador de al menos 24 px con aria-haspopup, aria-expanded y estado activo en el nombre (el popover sigue siendo deuda de la Fase 5)", () => {
  const code = source("components/ColumnHeaderFilter.tsx");

  assert.match(code, /h-6 w-6/);
  assert.match(code, /aria-haspopup="dialog"/);
  assert.match(code, /aria-expanded=\{open\}/);
  assert.match(code, /\(filtro activo\)/);
  assert.match(code, /createPortal/);                                                                 // el popover propio se conserva
});

// --- Pagination y TableFooter -----------------------------------------------------------------------------------------------------------------

test("páginas visibles: todas con 7 o menos; con más, hasta 7 elementos con elipsis y los extremos siempre presentes", () => {
  assert.deepEqual(pageItems(1, 1), [1]);
  assert.deepEqual(pageItems(3, 7), [1, 2, 3, 4, 5, 6, 7]);
  assert.deepEqual(pageItems(1, 20), [1, 2, 3, 4, 5, "gap", 20]);
  assert.deepEqual(pageItems(4, 20), [1, 2, 3, 4, 5, "gap", 20]);
  assert.deepEqual(pageItems(10, 20), [1, "gap", 9, 10, 11, "gap", 20]);
  assert.deepEqual(pageItems(17, 20), [1, "gap", 16, 17, 18, 19, 20]);
  assert.deepEqual(pageItems(20, 20), [1, "gap", 16, 17, 18, 19, 20]);

  for (const total of [8, 9, 20, 100]) {
    for (let page = 1; page <= total; page += 1) {
      const items = pageItems(page, total);

      assert.ok(items.length <= 7, `${page}/${total}`);
      assert.equal(items[0], 1);
      assert.equal(items[items.length - 1], total);
      assert.ok(items.includes(page), `${page}/${total}`);
    }
  }
});

test("rango: «1–25 de 87 usuarios», una sola fila y vacío; con formato local para registros", () => {
  const base = { singular: "usuario", plural: "usuarios" };

  assert.equal(rangeLabel({ page: 1, pageSize: 25, total: 87, shown: 25, ...base }), "1–25 de 87 usuarios");
  assert.equal(rangeLabel({ page: 4, pageSize: 25, total: 87, shown: 12, ...base }), "76–87 de 87 usuarios");
  assert.equal(rangeLabel({ page: 1, pageSize: 25, total: 1, shown: 1, ...base }), "1 usuario");
  assert.equal(rangeLabel({ page: 1, pageSize: 25, total: 0, shown: 0, ...base }), "0 usuarios");
  assert.equal(rangeLabel({ page: 2, pageSize: 50, total: 1200, shown: 50, singular: "registro", plural: "registros", format: (n) => n.toLocaleString("es-MX") }), "51–100 de 1,200 registros");
});

test("Pagination: nav «Paginación», Anterior/Siguiente con nombre, página actual con aria-current, extremos deshabilitados, hover bg-hover", () => {
  const first = html(createElement(Pagination, { page: 1, totalPages: 12, onPageChange: () => {} }));
  const last = html(createElement(Pagination, { page: 12, totalPages: 12, onPageChange: () => {} }));
  const middle = html(createElement(Pagination, { page: 6, totalPages: 12, onPageChange: () => {} }));

  assert.match(first, /<nav aria-label="Paginación"/);
  assert.match(first, /<button[^>]*disabled=""[^>]*aria-label="Página anterior"|<button[^>]*aria-label="Página anterior"[^>]*disabled=""/);
  assert.doesNotMatch(first, /aria-label="Página siguiente"[^>]*disabled=""/);
  assert.match(last, /aria-label="Página siguiente"[^>]*disabled=""|disabled=""[^>]*aria-label="Página siguiente"/);
  assert.match(middle, /aria-current="page"[^>]*aria-label="Página 6"|aria-label="Página 6"[^>]*aria-current="page"/);
  assert.equal(count(middle, 'aria-current="page"'), 1);
  assert.match(middle, /hover:bg-hover/);
  assert.doesNotMatch(middle, /hover:bg-primary-soft/);
  assert.equal(count(middle.match(/<ul[\s\S]*?<\/ul>/)[0], "…"), 2);                                    // dos elipsis (1 … 5 6 7 … 12)
});

test("Pagination móvil (< 768 px): solo Anterior · «Página n de N» · Siguiente; los números se ocultan; sin selector de filas", () => {
  const markup = html(createElement(Pagination, { page: 3, totalPages: 10, onPageChange: () => {} }));

  assert.match(markup, /<span[^>]*md:hidden[^>]*aria-live="polite">Página 3 de 10<\/span>/);
  assert.match(markup, /<ul class="hidden items-center gap-1 md:flex">/);
  assert.equal(html(createElement(Pagination, { page: 1, totalPages: 1, onPageChange: () => {} })), "", "una página: sin navegación");

  for (const file of ["components/ui/Pagination.tsx", "components/ui/TableFooter.tsx"]) {
    assert.doesNotMatch(source(file), /<select|page_size|pageSizeOptions/, file);                    // NO IMPLEMENTADO — SIN SOPORTE FUNCIONAL
  }

  assert.match(source("components/ui/Pagination.tsx"), /NO IMPLEMENTADO — SIN SOPORTE FUNCIONAL/);
});

test("TableFooter: rango a la izquierda con aria-live y paginación a la derecha, dentro del contenedor de la tabla", () => {
  const markup = html(createElement(TableFooter, { page: 2, pageSize: 25, total: 87, shown: 25, singular: "usuario", plural: "usuarios", onPageChange: () => {} }));

  assert.match(markup, /<p[^>]*aria-live="polite">26–50 de 87 usuarios<\/p>/);
  assert.match(markup, /<nav aria-label="Paginación"/);
  assert.ok(markup.indexOf("26–50") < markup.indexOf("<nav"));
  assert.match(markup, /border-t border-line/);

  const custom = html(createElement(TableFooter, { page: 1, pageSize: 50, total: 10, shown: 10, singular: "registro", plural: "registros", summary: "0 registros coinciden", onPageChange: () => {} }));

  assert.match(custom, /0 registros coinciden/);
  assert.doesNotMatch(custom, /<nav/, "una sola página: sin navegación pero con el rango");
});

test("Registros y Accesos usan TableFooter (un solo generador del texto del rango); ya no hay <Pagination> suelta ni rango repetido a mano", () => {
  const records = source("components/RecordsTable.tsx");
  const access = source("components/access/AccessManager.tsx");

  assert.match(records, /<TableFooter\s+page=\{currentPage\}\s+pageSize=\{pageSize\}\s+total=\{view\.total\}/);
  assert.doesNotMatch(records, /<Pagination|Mostrando/);
  assert.match(access, /<TableFooter/);
  assert.doesNotMatch(access, /<Pagination/);
  assert.match(access, /<TableFooter[\s\S]*?<\/Card>/);                                               // dentro de la tarjeta de la tabla
});

// --- Responsive y MINOR-2 ---------------------------------------------------------------------------------------------------------------------

test("D-P3-3: Organizaciones, Catálogos, Inactivos, Solicitudes y Accesos usan tarjetas < 768 px y tabla desde 768 px (sin scroll horizontal en móvil)", () => {
  for (const file of [ORG_PAGE, INACTIVE_PAGE, "components/access/DeletionRequestsList.tsx", "components/access/AccessManager.tsx"]) {
    const code = source(file);

    assert.match(code, /<ul className="divide-y divide-line md:hidden">/, `${file}: tarjetas`);
    assert.match(code, /<div className="hidden overflow-x-auto md:block">/, `${file}: tabla desde 768 px`);
    assert.doesNotMatch(code, /sm:hidden|sm:block/, `${file}: corte antiguo de 640 px`);
  }
});

test("Resumen general: las organizaciones son tarjetas (logotipo, nombre, catálogos, registros autorizados y una sola acción directa) sin desbordes", () => {
  const code = source("components/OrganizationsGrid.tsx");

  assert.doesNotMatch(code, /<table|<th |overflow-x-auto|min-w-\[|min-w-max|sm:hidden|sm:block/);
  assert.match(code, /<OrganizationLogo[\s\S]*?fallback=\{<OrgAvatar organization=\{organization\} size="lg" \/>\}/);   // logotipo propio; sin logo, el avatar de la organización
  assert.match(code, /showCode && organization\.codigo/);                                              // el código sigue como dato secundario (solo si llegó)
  assert.match(code, /Registros autorizados/);
  assert.match(code, /formatCount\(stats\.registros\)/);                                              // un total no calculable se dice «No disponible», nunca 0
  assert.equal(count(code, "className={btnRowPrimary}"), 1);                                          // una acción directa (Abrir); Editar va en el menú de la tarjeta
  assert.match(code, /<RowActionsMenu label=\{`Acciones de \$\{organization\.nombre\}`\}>/);
  assert.match(code, /organizationHome\(organization\.organizacion_id\)/);                            // acceso directo al resumen de la organización
});

test("tarjetas móviles: conservan información primaria, estado y acciones (sin perder datos críticos)", () => {
  const inactive = source(INACTIVE_PAGE);
  const requests = source("components/access/DeletionRequestsList.tsx");
  const org = source(ORG_PAGE);

  assert.match(inactive, /Última actualización: \{catalog\.fecha_actualizacion/);
  assert.match(inactive, /<Badge tone="neutral">Sin solicitud<\/Badge>/);
  assert.match(requests, /Solicitada por \{request\.borrado_solicitado_por \|\| "—"\}/);
  assert.match(requests, /<DeletionStatusBadge kind="catalog" id=\{request\.catalogo_id\} idle="Pendiente" \/>/);
  assert.match(requests, /request\.organizacion_nombre \|\| "Organización"/);
  assert.match(org, /<Badge tone=\{catalog\.permite_imagenes \? "primary" : "neutral"\}>/);
});

test("Campos conserva sus affordances funcionales (asa, flechas, Editar) y Eliminar es un botón de icono visible", () => {
  const code = source("components/CatalogFieldsTable.tsx");

  assert.match(code, /<MoveButtons/);
  assert.match(code, /aria-label=\{`Editar campo \$\{field\.nombre_campo\}`\}/);
  assert.match(code, /Arrastrar para cambiar el orden/);
  assert.match(code, /\{!field\.protection && \(\s*<RowActionButtons/);
});

// --- Acciones principales ---------------------------------------------------------------------------------------------------------------------

test("D-P3-1: «Nuevo registro» y Exportar viven en el PageHeader; en el estado vacío el CTA contextual sustituye a la acción de la cabecera (sin duplicar)", () => {
  const page = source(CATALOG_PAGE);

  assert.match(page, /const emptyCatalog = recordsResponse !== null && recordsResponse\.total_unfiltered === 0 && !historic && !retains;/);
  assert.match(page, /const showTable = recordsResponse !== null && !viewStale && !emptyCatalog;/);
  assert.match(page, /actions=\{\s*showTable \? \(\s*<>\s*<ExportButton[\s\S]*?<Can organizationId=\{organizationId\} capability="WRITE_RECORDS">[\s\S]*?<NewRecordButton /);
  assert.match(page, /title="Este catálogo todavía no tiene registros\."[\s\S]*?capability="WRITE_RECORDS"[\s\S]*?<NewRecordButton /);
  // «Nuevo registro» es el enlace primario a la pagina completa /new (ya no hay ventana de captura rapida).
  assert.match(source("components/NewRecordButton.tsx"), /<Link\s+href=\{newRecordHref\(organizationId, catalogId, origin\)\}\s+className=\{btnPrimary\}[\s\S]*?Nuevo registro\s*<\/Link>/);
  assert.doesNotMatch(source("components/RecordsTable.tsx"), /<ExportButton|toolbarActions|>\s*Nuevo registro\s*</);
});

test("D-P3-2: «Nuevo catálogo» pasa al PageHeader de la organización (visible en todas las pestañas) con la misma capacidad; el estado vacío ya no la duplica", () => {
  const page = source(ORG_PAGE);
  const header = page.slice(page.indexOf("<PageHeader"), page.indexOf("<OrganizationTabPanel"));

  assert.match(header, /<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<Link href=\{newCatalogHref\} className=\{btnPrimary\}>/);
  assert.match(page, /nav=\{<OrganizationTabList \/>\}/);                                              // el PageHeader abarca las pestañas
  assert.equal(count(page, "Nuevo catálogo"), 2);                                                      // PageHeader + texto del estado vacío («con «Nuevo catálogo»»)
  assert.doesNotMatch(page.slice(page.indexOf("const catalogsPanel"), page.indexOf("<SidebarCatalogsSync")), /<Link href=\{newCatalogHref\}/);
});

test("«Agregar usuario» pasa al PageHeader de /accesos con el mismo permiso y el mismo diálogo (evento, sin duplicar estado)", () => {
  const page = source("app/accesos/page.tsx");
  const action = source("components/access/AddUserAction.tsx");
  const events = source("lib/accessEvents.ts");

  assert.match(page, /actions=\{<AddUserAction \/>\}/);
  assert.match(action, /canSeeAccessMenu\(appUser\)/);
  assert.match(action, /className=\{btnPrimary\}/);
  assert.match(events, /ADD_USER_REQUEST_EVENT = "access:add-user-request"/);
  assert.match(source("components/access/AccessManager.tsx"), /window\.addEventListener\(ADD_USER_REQUEST_EVENT, open\)/);
  assert.match(source("components/access/AccessManager.tsx"), /<AddUserDialog/);
});

test("las acciones ya conformes no se movieron: «Nueva organización» (Inicio) y «Nuevo campo» (Campos) siguen en su PageHeader", () => {
  assert.match(source("app/page.tsx"), /const newOrganization = \([\s\S]*?Nueva organización[\s\S]*?actions=\{[\s\S]*?\{newOrganization\}/);
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx"), /Nuevo campo/);
});

// --- Alcance ----------------------------------------------------------------------------------------------------------------------------------

test("sin colores fuera de tokens en las primitivas nuevas (claro/oscuro) y sin z-index global nuevo", () => {
  for (const file of [
    "components/ui/RowActionsMenu.tsx",
    "components/ui/FilterBar.tsx",
    "components/ui/SearchInput.tsx",
    "components/ui/Pagination.tsx",
    "components/ui/TableFooter.tsx",
    "lib/tableAlign.ts",
    "lib/pagination.ts",
  ]) {
    const code = source(file);

    assert.doesNotMatch(code, /#[0-9a-fA-F]{3,8}\b/, `${file}: color literal`);
    assert.doesNotMatch(code, /\b(?:bg|text|border)-(?:white|black|gray|slate|zinc|neutral|stone|purple|violet)-?\d*\b/, `${file}: color fuera de tokens`);
  }

  // Único z-index nuevo: el panel del menú (z-40, igual que los demás popovers existentes); sin tocar z-index global.
  for (const file of ["components/ui/FilterBar.tsx", "components/ui/SearchInput.tsx", "components/ui/Pagination.tsx", "components/ui/TableFooter.tsx"]) {
    assert.doesNotMatch(source(file), /\bz-\d|z-\[/, file);
  }

  assert.equal(count(source("components/ui/RowActionsMenu.tsx"), "z-40"), 1);
});

test("el menú no usa estilos en línea fuera de la posición dinámica y no toca la CSP", () => {
  const code = source("components/ui/RowActionsMenu.tsx");

  assert.equal(count(code, "style={"), 1);                                                             // solo top/right del panel abierto (propiedades CSSOM, compatibles con la CSP)
  assert.match(code, /style=\{open && position \? \{ top: position\.top, right: position\.right \} : undefined\}/);
  assert.doesNotMatch(source("lib/csp.ts"), /RowActionsMenu|FilterBar/);
});

test("RowActionButtons: las mismas acciones como botones sueltos de icono, con nombre y ayuda, sin menú ni separador", () => {
  const markup = html(createElement(RowActionButtons, { label: "Acciones de X" }, createElement(RowMenuItem, { icon: Trash2, danger: true }, "Eliminar"), createElement(RowMenuSeparator)));

  assert.match(markup, /role="group" aria-label="Acciones de X"/);
  assert.match(markup, /<button type="button" aria-label="Eliminar" data-tooltip="Eliminar" class="[^"]*text-danger/);
  assert.doesNotMatch(markup, /role="menu|aria-haspopup|role="separator"/);
});
