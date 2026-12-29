// AI-DS-V1-MIGRATION-PHASE-2-PAGE-HEADER-NAVIGATION (`npm test`): Page Header, migas de pan, pestañas (SubNav y OrganizationTabs) y SegmentedControl siguen el AI DS v1.0 vigente
// (GrupoGranauto/autoinsights-design-system @ e4f0568). Evidencia: UNIT TEST (render estatico, funciones puras y guardas sobre el codigo fuente). Solo presentacion y estructura:
// rutas, permisos, llamadas al backend, CSP y z-index no cambian.
//
// Decisiones del Owner: D1 primer nivel SIN migas; D2 h1 con el token --text-ai-h1 (28 px; 24 px en movil); D3 raiz «Organizaciones» en las rutas de una organizacion;
// D4 SegmentedControl conserva radiogroup (EXCEPCION SEMANTICA APROBADA frente al aria-pressed del ejemplo del sistema).
import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

// PageHeader dibuja las migas (PageBreadcrumb → ShellContext → AuthContext → Firebase): configuracion ficticia solo para estas pruebas (getAuth no abre red al inicializar).
process.env.NEXT_PUBLIC_FIREBASE_API_KEY ||= "test-api-key";
process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ||= "test-project";

const { buildBreadcrumbs, visibleBreadcrumbs, parentCrumb } = await loadTsx("@/lib/breadcrumbs");
const { default: Breadcrumb } = await loadTsx("@/components/ui/Breadcrumb");
const { default: PageHeader } = await loadTsx("@/components/ui/PageHeader");
const { default: SubNav } = await loadTsx("@/components/ui/SubNav");
const { default: SegmentedControl } = await loadTsx("@/components/ui/SegmentedControl");
const { tabClass, tabsRowClass, tabsScrollClass } = await loadTsx("@/components/ui/tabs");
const { OrganizationTabsProvider, OrganizationTabList, OrganizationTabPanel } = await loadTsx("@/components/OrganizationTabs");

const SRC = fileURLToPath(new URL("../src/", import.meta.url));
const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (file) => read(new URL(`../src/${file}`, import.meta.url));
const html = (element) => renderToStaticMarkup(element);
const count = (text, needle) => text.split(needle).length - 1;

const context = {
  organizationNames: { o1: "Granauto" },
  labels: { "catalog:c1": "Vendedores", "user:u1": "Ana Perez" },
};

const crumbs = (pathname, ctx = context) => buildBreadcrumbs(pathname, ctx);

// --- Migas: logica pura (lib/breadcrumbs) --------------------------------------------------------------------------------------------

test("D1: las paginas de primer nivel NO llevan migas (Inicio, Accesos, Solicitudes de borrado)", () => {
  assert.deepEqual(crumbs("/"), []);
  assert.deepEqual(crumbs("/accesos"), []);
  assert.deepEqual(crumbs("/deletion-requests"), []);
  assert.deepEqual(crumbs("/login"), []);
  assert.deepEqual(crumbs(""), []);
});

test("/accesos/[userId]: Accesos (enlace) › nombre del usuario; sin nombre registrado, «Configurar usuario»; el id se decodifica", () => {
  assert.deepEqual(crumbs("/accesos/u1"), [{ label: "Accesos", href: "/accesos" }, { label: "Ana Perez" }]);
  assert.deepEqual(crumbs("/accesos/otro"), [{ label: "Accesos", href: "/accesos" }, { label: "Configurar usuario" }]);
  assert.equal(crumbs("/accesos/a%40b", { ...context, labels: { "user:a@b": "Con arroba" } })[1].label, "Con arroba");
  assert.equal(crumbs("/accesos/%E0%A4%A", context)[1].label, "Configurar usuario", "un % mal formado no rompe");
});

test("D3: las rutas de una organizacion parten de «Organizaciones»; nunca de «Inicio»", () => {
  assert.deepEqual(crumbs("/organizations/new"), [{ label: "Organizaciones", href: "/" }, { label: "Nueva organización" }]);
  assert.deepEqual(crumbs("/organizations/o1"), [
    { label: "Organizaciones", href: "/" },
    { label: "Granauto", href: "/organizations/o1" },
  ]);
  assert.equal(crumbs("/organizations/o2")[1].label, "Organización", "sin nombre conocido, etiqueta generica (sin pedir nada al backend)");

  for (const route of ["/organizations/o1", "/organizations/o1/roles", "/organizations/o1/catalogs/c1/fields/new"]) {
    assert.equal(crumbs(route)[0].label, "Organizaciones");
    assert.ok(!crumbs(route).some((crumb) => crumb.label === "Inicio"));
  }
});

test("paginas de una organizacion: Configuracion, Roles y usuarios, Auditoria, Nuevo catalogo y Catalogos inactivos", () => {
  const base = [{ label: "Organizaciones", href: "/" }, { label: "Granauto", href: "/organizations/o1" }];

  assert.deepEqual(crumbs("/organizations/o1/edit"), [...base, { label: "Configuración" }]);
  assert.deepEqual(crumbs("/organizations/o1/roles"), [...base, { label: "Roles y usuarios" }]);
  assert.deepEqual(crumbs("/organizations/o1/audit"), [...base, { label: "Auditoría" }]);
  assert.deepEqual(crumbs("/organizations/o1/catalogs/new"), [...base, { label: "Nuevo catálogo" }]);
  assert.deepEqual(crumbs("/organizations/o1/catalogs/inactive"), [...base, { label: "Catálogos inactivos" }]);
});

test("niveles anidados del catalogo: registros, campos, campo nuevo/editar, importar, registro nuevo/editar; la etiqueta del catalogo viene del contexto", () => {
  const catalog = "/organizations/o1/catalogs/c1";
  const upToCatalog = [
    { label: "Organizaciones", href: "/" },
    { label: "Granauto", href: "/organizations/o1" },
    { label: "Vendedores", href: catalog },
  ];

  assert.deepEqual(crumbs(catalog), upToCatalog);
  assert.deepEqual(crumbs(`${catalog}/fields`), [...upToCatalog, { label: "Campos", href: `${catalog}/fields` }]);
  assert.deepEqual(crumbs(`${catalog}/fields/new`), [...upToCatalog, { label: "Campos", href: `${catalog}/fields` }, { label: "Nuevo campo" }]);
  assert.deepEqual(crumbs(`${catalog}/fields/f1/edit`), [...upToCatalog, { label: "Campos", href: `${catalog}/fields` }, { label: "Editar campo" }]);
  assert.deepEqual(crumbs(`${catalog}/import`), [...upToCatalog, { label: "Importar" }]);
  assert.deepEqual(crumbs(`${catalog}/new`), [...upToCatalog, { label: "Nuevo registro" }]);
  assert.deepEqual(crumbs(`${catalog}/records/r1/edit`), [...upToCatalog, { label: "Editar registro" }]);
  assert.equal(crumbs("/organizations/o1/catalogs/c9")[2].label, "Catálogo", "sin etiqueta registrada, «Catálogo»");
});

test("la pagina actual (ultima miga) no lleva enlace y una sola miga no se dibuja", () => {
  for (const route of ["/accesos/u1", "/organizations/new", "/organizations/o1", "/organizations/o1/catalogs/c1/import"]) {
    const list = crumbs(route);

    assert.equal(list[list.length - 1].href === undefined || route === "/organizations/o1", true, route);
  }

  assert.deepEqual(visibleBreadcrumbs([{ label: "Solo" }]), []);
  assert.deepEqual(visibleBreadcrumbs([]), []);
  assert.equal(visibleBreadcrumbs(crumbs("/organizations/o1")).length, 2);
});

test("nivel anterior (movil): la miga inmediata anterior con enlace; null si no hay", () => {
  assert.deepEqual(parentCrumb(crumbs("/accesos/u1")), { label: "Accesos", href: "/accesos" });
  assert.deepEqual(parentCrumb(crumbs("/organizations/o1")), { label: "Organizaciones", href: "/" });
  assert.deepEqual(parentCrumb(crumbs("/organizations/o1/catalogs/c1/fields/new")), { label: "Campos", href: "/organizations/o1/catalogs/c1/fields" });
  assert.deepEqual(parentCrumb([{ label: "A" }, { label: "B", href: "/b" }, { label: "C" }]), { label: "B", href: "/b" });
  assert.deepEqual(parentCrumb([{ label: "A", href: "/a" }, { label: "B" }, { label: "C" }]), { label: "A", href: "/a" }, "salta una miga sin enlace");
  assert.equal(parentCrumb([{ label: "Solo" }]), null);
  assert.equal(parentCrumb([]), null);
});

test("la logica de migas es pura: sin React, sin hooks, sin efectos ni red", () => {
  const lib = source("lib/breadcrumbs.ts");

  assert.doesNotMatch(lib, /from "react"|use client|useState|useEffect|fetch\(|authFetch|window\.|document\./);
  assert.match(lib, /export function buildBreadcrumbs/);
});

// --- Componente Breadcrumb ----------------------------------------------------------------------------------------------------------

test("Breadcrumb: nav «Ruta» con ol, niveles anteriores como enlaces y la pagina actual con aria-current", () => {
  const markup = html(createElement(Breadcrumb, { items: crumbs("/organizations/o1/catalogs/c1/import") }));

  assert.match(markup, /<nav aria-label="Ruta"/);
  assert.match(markup, /<ol class="hidden[^"]*md:flex/);
  assert.equal(count(markup, "<li"), 4);
  assert.match(markup, /<a[^>]*href="\/"[^>]*>Organizaciones<\/a>/);
  assert.match(markup, /<a[^>]*href="\/organizations\/o1"[^>]*>Granauto<\/a>/);
  assert.match(markup, /<span[^>]*aria-current="page"[^>]*>Importar<\/span>/);
  assert.equal(count(markup, 'aria-current="page"'), 1);
  assert.match(markup, /text-\[13px\]/);
  assert.doesNotMatch(markup, /style=/);
});

test("Breadcrumb movil: solo «← Nivel anterior» hacia el padre real, con nombre accesible que dice cual es; la cadena completa queda oculta", () => {
  const markup = html(createElement(Breadcrumb, { items: crumbs("/organizations/o1/catalogs/c1/fields/new") }));

  assert.match(markup, /<a(?=[^>]*aria-label="Nivel anterior: Campos")(?=[^>]*href="\/organizations\/o1\/catalogs\/c1\/fields")(?=[^>]*md:hidden)[^>]*>/);
  assert.match(markup, />Nivel anterior<\/a>/);
  assert.match(markup, /<svg[^>]*aria-hidden="true"/);
  assert.match(markup, /<ol class="hidden/);
});

test("Breadcrumb no dibuja nada en primer nivel ni con una sola miga", () => {
  assert.equal(html(createElement(Breadcrumb, { items: crumbs("/accesos") })), "");
  assert.equal(html(createElement(Breadcrumb, { items: [{ label: "Solo" }] })), "");
});

test("el componente visual no resuelve rutas: recibe items y no usa hooks ni contexto", () => {
  const component = source("components/ui/Breadcrumb.tsx");

  assert.doesNotMatch(component, /usePathname|useShell|useContext|use client|parseShellPath/);
  assert.match(component, /from "@\/lib\/breadcrumbs"/);
});

// --- Ubicacion: PageHeader, no Topbar -----------------------------------------------------------------------------------------------

// ENCABEZADO COMPACTO GLOBAL (2026-12-04) — actualiza la decision de la Fase 2: las migas y el titulo vuelven a verse en la barra superior, pero la fuente sigue siendo el PageHeader
// (PageTitleBar, por portal al hueco de la Topbar). La Topbar no resuelve rutas ni importa Breadcrumbs: solo ofrece el hueco.
test("encabezado compacto: la Topbar ofrece el hueco del titulo sin resolver migas; el PageHeader las dibuja ahi por portal", () => {
  const topbar = source("components/shell/Topbar.tsx");
  const bar = source("components/shell/PageTitleBar.tsx");

  assert.doesNotMatch(topbar, /Breadcrumb/);
  assert.equal(existsSync(new URL("../src/components/shell/Breadcrumbs.tsx", import.meta.url)), false);
  assert.match(topbar, /<header className="group\/topbar sticky top-0 z-30 flex h-\(--ai-header-height\) items-stretch border-b border-line bg-surface">/, "misma barra de 64 px");
  assert.match(topbar, /<div ref=\{setPageTitleSlot\} className="min-w-0 flex-1" \/>/);
  assert.match(bar, /createPortal\(block, pageTitleSlot\)/);
  assert.match(source("components/ui/PageHeader.tsx"), /<PageTitleBar title=\{title\} status=\{status\} description=\{description\} breadcrumb=\{breadcrumb\} \/>/);
});

test("PageHeader dibuja las migas de la ruta por omision (PageBreadcrumb) y acepta null para omitirlas", () => {
  const header = source("components/ui/PageHeader.tsx");
  const connector = source("components/shell/PageBreadcrumb.tsx");

  assert.match(header, /breadcrumb = <PageBreadcrumb \/>/);
  assert.match(connector, /usePathname/);
  assert.match(connector, /buildBreadcrumbs\(pathname, \{ organizationNames, labels \}\)/);
  assert.doesNotMatch(connector, /fetch\(|authFetch/, "las etiquetas salen del contexto: sin llamadas nuevas");

  const withoutCrumbs = html(createElement(PageHeader, { title: "Titulo", breadcrumb: null }));

  assert.doesNotMatch(withoutCrumbs, /<nav/);
});

test("PageHeader muestra las migas arriba del titulo cuando se le pasan", () => {
  const markup = html(createElement(PageHeader, { title: "Importar", breadcrumb: createElement(Breadcrumb, { items: crumbs("/accesos/u1") }) }));

  assert.ok(markup.indexOf("<nav") < markup.indexOf("<h1"));
});

// --- PageHeader -------------------------------------------------------------------------------------------------------------------

test("D2 actualizada (encabezado compacto): un solo h1 de 18 px en la barra, truncado con el titulo completo en el tooltip, sin estilos en linea", () => {
  const markup = html(createElement(PageHeader, { title: "Vendedores", breadcrumb: null }));

  assert.match(markup, /<h1 data-tooltip="Vendedores" class="min-w-0 truncate text-lg font-semibold leading-6 tracking-\[-0\.01em\] text-ink">Vendedores<\/h1>/);
  assert.equal(count(markup, "<h1"), 1);
  assert.doesNotMatch(markup, /text-xl|sm:text-2xl|style=/);
});

test("descripcion: en la barra (texto, truncada, >= xl) y en el contenido por debajo de xl, sin duplicarse a ningun ancho; sin descripcion no se dibuja el bloque", () => {
  const withDescription = html(createElement(PageHeader, { title: "T", description: "Descripcion", breadcrumb: null }));
  const rich = html(createElement(PageHeader, { title: "T", description: createElement("span", null, "Rica"), breadcrumb: null }));

  assert.match(withDescription, /<p data-tooltip="Descripcion" class="hidden min-w-0 shrink-\[999\] truncate text-sm text-secondary xl:block">/);
  assert.match(withDescription, /<div class="text-sm text-secondary xl:hidden">Descripcion<\/div>/);
  assert.doesNotMatch(rich, /<p (title|data-tooltip)=/, "una descripcion con marcado no se trunca en la barra");
  assert.match(rich, /<div class="text-sm text-secondary "><span>Rica<\/span><\/div>/);
  assert.equal(html(createElement(PageHeader, { title: "T", breadcrumb: null })).includes("space-y-3"), false);
  assert.doesNotMatch(html(createElement(PageHeader, { title: "T", breadcrumb: null })), /text-secondary/);
});

test("acciones a la derecha en la fila de datos y, en movil, a todo el ancho; sin filete propio ni relleno inferior", () => {
  const markup = html(
    createElement(PageHeader, { title: "T", breadcrumb: null, actions: createElement("button", { type: "button" }, "Nuevo") }),
  );

  assert.match(markup, /flex flex-wrap items-center justify-between/);
  assert.match(markup, /<div class="flex w-full flex-wrap items-center gap-2 md:w-auto"><button/);
  assert.doesNotMatch(markup, /border-b|border-line|pb-5/);
  assert.ok(markup.indexOf(">T</h1>") < markup.indexOf("Nuevo"));
});

test("responsive: el bloque de titulo se parte en lineas (basis-72, flex-wrap) y no desborda", () => {
  const markup = html(createElement(PageHeader, { title: "T", breadcrumb: null }));

  assert.match(markup, /min-w-0 truncate/, "el titulo se trunca en la barra, no desborda");
  const withRow = html(createElement(PageHeader, { title: "T", breadcrumb: null, meta: createElement("p", null, "m") }));
  assert.match(withRow, /min-w-0 flex-1 basis-72/);
  assert.match(withRow, /flex flex-wrap items-center justify-between gap-x-6 gap-y-3/);
});

test("ninguna cabecera de pagina pone mas de una accion primaria ni mas de 3 acciones (D: las barras de herramientas son de la Fase 3)", () => {
  const files = [];

  (function walk(dir) {
    for (const entry of readdirSync(dir)) {
      const full = path.join(dir, entry);

      if (statSync(full).isDirectory()) {
        walk(full);
      } else if (/\.tsx$/.test(entry)) {
        files.push(full);
      }
    }
  })(path.join(SRC, "app"));

  let inspected = 0;

  for (const file of files) {
    const code = read(file);

    for (const match of code.matchAll(/<PageHeader\b[\s\S]*?\n\s*\/>/g)) {
      const actions = match[0].match(/actions=\{([\s\S]*?)\n\s{8,10}\}\n/);

      inspected += 1;

      if (actions) {
        assert.ok(count(actions[1], "btnPrimary") <= 1, `${file}: mas de una accion primaria en el PageHeader`);
        assert.ok(count(actions[1], "<Link") + count(actions[1], "<Create") + count(actions[1], "<Button") <= 3, `${file}: mas de 3 acciones`);
      }
    }
  }

  assert.ok(inspected >= 15, `se inspeccionaron ${inspected} cabeceras`);
});

test("/accesos/[userId]: sin el enlace «Volver a Accesos» (la miga es el retorno) y sin cambiar la navegacion funcional", () => {
  const page = source("app/accesos/[userId]/page.tsx");

  assert.doesNotMatch(page, /Volver a Accesos|ArrowLeft/);
  assert.match(page, /<UserAccessDetail userId=\{userId\} \/>/);
});

test("Roles y usuarios: la descripcion cabe en una linea y la aclaracion sobre ADMIN/VIEWER/EDITOR pasa al dato de contexto sin perder texto", () => {
  const page = source("app/organizations/[organizationId]/roles/page.tsx");

  assert.match(page, /description="Consulta los usuarios y sus roles dentro de esta organización\."/);
  assert.match(page, /meta=\{\s*<p className="text-sm text-muted">\s*Aquí solo se concede ADMIN \(a quien aún no ha entrado, lo tendrá en cuanto inicie sesión con Google\); VIEWER y EDITOR, con sus catálogos, se administran desde Accesos\./);
});

// --- Pestañas: un solo estilo ------------------------------------------------------------------------------------------------------

test("estilo unico de pestañas (AI DS Tabs): 44 px, gap de 24 px, 14 px Medium, activa con primary e indicador de 2 px, inactiva secundaria que pasa a ink en hover", () => {
  const active = tabClass(true);
  const idle = tabClass(false);

  for (const klass of [active, idle]) {
    assert.match(klass, /\bh-11\b/);
    assert.match(klass, /\btext-sm\b/);
    assert.match(klass, /\bfont-medium\b/);
    assert.match(klass, /\bborder-b-2\b/);
    assert.match(klass, /whitespace-nowrap/);
    assert.match(klass, /focus-visible:-outline-offset-2/);
  }

  assert.match(active, /border-primary text-primary/);
  assert.match(idle, /border-transparent text-secondary hover:text-ink/);
  assert.doesNotMatch(idle, /hover:border|hover:bg|rounded/, "sin subrayado en hover ni fondos ni pildoras");
  assert.match(tabsRowClass, /\bgap-6\b/);
  assert.match(tabsRowClass, /border-b border-line/);
  assert.match(tabsScrollClass, /overflow-x-auto/);
});

test("SubNav (enlaces de ruta) usa el estilo unico, sin iconos; el actual con aria-current", () => {
  const markup = html(
    createElement(SubNav, {
      label: "Secciones del catalogo",
      items: [
        { label: "Registros", href: "/a", current: true },
        { label: "Campos", href: "/a/fields" },
      ],
    }),
  );

  assert.match(markup, /<nav aria-label="Secciones del catalogo" class="[^"]*overflow-x-auto/);
  assert.match(markup, /<ul class="flex min-w-max gap-6 border-b border-line">/);
  assert.match(markup, /<a(?=[^>]*aria-current="page")(?=[^>]*href="\/a")(?=[^>]*h-11)(?=[^>]*border-primary text-primary)/);
  assert.match(markup, /<a(?=[^>]*href="\/a\/fields")(?=[^>]*text-secondary hover:text-ink)/);
  assert.equal(count(markup, 'aria-current="page"'), 1);
  assert.doesNotMatch(markup, /<svg/);
  assert.doesNotMatch(source("components/CatalogSubNav.tsx"), /lucide-react|icon:/);
});

test("SubNav y OrganizationTabs comparten el mismo estilo: ambos usan tabClass y ninguno define su propio subrayado", () => {
  for (const file of ["components/ui/SubNav.tsx", "components/OrganizationTabs.tsx"]) {
    const code = source(file);

    assert.match(code, /from "@\/components\/ui\/tabs"/, file);
    assert.match(code, /tabClass\(/, file);
    assert.doesNotMatch(code, /border-b-2|border-primary|hover:border/, `${file}: sin estilos propios de pestaña`);
  }
});

test("OrganizationTabs: tablist con tab/aria-selected/aria-controls, Catalogos activa por omision, tabindex itinerante y panel inactivo oculto", () => {
  const markup = html(
    createElement(
      OrganizationTabsProvider,
      { plans: true },
      createElement(OrganizationTabList),
      createElement(OrganizationTabPanel, { id: "catalogs" }, "Panel A"),
      createElement(OrganizationTabPanel, { id: "objectives" }, "Panel B"),
    ),
  );
  const tabs = [...markup.matchAll(/<button[^>]*role="tab"[^>]*>/g)].map((match) => match[0]);

  assert.match(markup, /role="tablist" aria-label="Secciones de la organización"/);
  assert.equal(tabs.length, 2);
  assert.match(tabs[0], /aria-selected="true"/);
  assert.match(tabs[0], /tabindex="0"/);
  assert.match(tabs[0], /aria-controls="org-panel-catalogs"/);
  assert.match(tabs[0], /border-primary text-primary/);
  assert.match(tabs[1], /aria-selected="false"/);
  assert.match(tabs[1], /tabindex="-1"/);
  assert.match(tabs[1], /aria-controls="org-panel-objectives"/);
  assert.match(markup, /<div id="org-panel-objectives" role="tabpanel" aria-labelledby="org-tab-objectives" hidden=""/);
  assert.doesNotMatch(markup, /<div id="org-panel-catalogs"[^>]*hidden/);
});

test("OrganizationTabs: flechas ←/→ cambian de pestaña y mueven el foco; sin rutas nuevas ni peticiones (la pestaña va en ?tab=)", () => {
  const code = source("components/OrganizationTabs.tsx");

  assert.match(code, /event\.key !== "ArrowRight" && event\.key !== "ArrowLeft"/);
  assert.match(code, /document\.getElementById\(`org-tab-\$\{next\.id\}`\)\?\.focus\(\)/);
  assert.doesNotMatch(code, /useRouter|usePathname|router\.|fetch\(|authFetch/);
});

test("OrganizationTabs forma una unidad con el PageHeader: una sola linea base (sin doble filete)", () => {
  const markup = html(
    createElement(
      OrganizationTabsProvider,
      { plans: true },
      createElement(PageHeader, { title: "Granauto", breadcrumb: null, nav: createElement(OrganizationTabList) }),
    ),
  );

  assert.equal(count(markup, "border-b border-line"), 1, "solo la fila de pestañas dibuja la linea");
  assert.doesNotMatch(markup, /<header[^>]*border/);
  assert.ok(markup.indexOf("</h1>") < markup.indexOf('role="tablist"'), "las pestañas van bajo el titulo, dentro de la cabecera");
  assert.match(source("app/organizations/[organizationId]/page.tsx"), /nav=\{<OrganizationTabList \/>\}/);
});

// --- SegmentedControl: D4 --------------------------------------------------------------------------------------------------------

const modes = [
  { value: "normal", label: "Normal" },
  { value: "calculated", label: "Calculado" },
];
const segmented = (props = {}) => html(createElement(SegmentedControl, { value: "normal", onChange: () => {}, options: modes, ariaLabel: "Modalidad", ...props }));

test("D4 — EXCEPCION SEMANTICA APROBADA: se conserva radiogroup/radio con seleccion exclusiva (no aria-pressed) y queda documentada", () => {
  const markup = segmented({ value: "calculated" });
  const code = source("components/ui/SegmentedControl.tsx");

  assert.match(markup, /role="radiogroup"/);
  assert.equal(count(markup, 'role="radio"'), 2);
  assert.equal(count(markup, 'aria-checked="true"'), 1, "seleccion exclusiva: una sola opcion activa");
  assert.doesNotMatch(markup, /aria-pressed/);
  assert.match(code, /D4 — EXCEPCION SEMANTICA APROBADA/);
  assert.match(code, /nextSegmentIndex\(states, index, event\.key\)/, "teclado de flechas, Inicio y Fin conservado");
});

test("SegmentedControl con la apariencia del sistema: pista bg-hover, opcion activa en superficie con elevacion 1, 28 px, 13 px Medium; sin borde ni anillo ni primary-soft", () => {
  const markup = segmented();
  const [selected, other] = [...markup.matchAll(/<button[^>]*role="radio"[^>]*>/g)].map((match) => match[0]);

  assert.match(markup, /<div role="radiogroup"[^>]*class="inline-flex gap-0\.5 rounded-md bg-hover p-0\.5"/);
  assert.match(selected, /h-7/);
  assert.match(selected, /text-\[13px\]/);
  assert.match(selected, /bg-surface text-ink shadow-ai-1/);
  assert.match(other, /text-secondary hover:text-ink/);
  assert.doesNotMatch(markup, /ring-1|ring-primary|border-line-strong|primary-soft|min-h-9/);
});

// --- Tokens y tema oscuro ---------------------------------------------------------------------------------------------------------

test("sin colores fuera de tokens (claro/oscuro): los componentes nuevos o cambiados solo usan utilidades de tokens", () => {
  for (const file of [
    "components/ui/Breadcrumb.tsx",
    "components/ui/PageHeader.tsx",
    "components/ui/tabs.ts",
    "components/ui/SubNav.tsx",
    "components/ui/SegmentedControl.tsx",
    "components/OrganizationTabs.tsx",
    "components/shell/PageBreadcrumb.tsx",
  ]) {
    const code = source(file);

    assert.doesNotMatch(code, /#[0-9a-fA-F]{3,8}\b/, `${file}: color literal`);
    assert.doesNotMatch(code, /\b(?:bg|text|border)-(?:white|black|gray|slate|zinc|neutral|stone|purple|violet)-?\d*\b/, `${file}: color fuera de tokens`);
    assert.doesNotMatch(code, /style=\{/, `${file}: estilo en linea`);
  }
});

test("alcance de la Fase 2: sin tocar Sidebar, AppShell, backend, CSP ni z-index global", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const shell = source("components/shell/AppShell.tsx");

  assert.match(sidebar, /bg-sidebar-gradient/);
  assert.match(shell, /Saltar al contenido/);
  assert.match(shell, /<main id="main-content"/);

  for (const file of ["components/ui/Breadcrumb.tsx", "components/ui/PageHeader.tsx", "components/ui/tabs.ts", "components/ui/SubNav.tsx", "components/OrganizationTabs.tsx"]) {
    assert.doesNotMatch(source(file), /\bz-\d|z-\[|zIndex|sticky/, `${file}: sin z-index ni sticky`);
  }
});
