// UI-PAGE-REDESIGN: patron de pagina (cabecera plana con estado y datos, navegacion contextual, barra de herramientas, secciones planas y acciones de formulario) (`npm test`).
// Evidencia: UNIT TEST (render estatico y guardas sobre el codigo fuente). Solo presentacion: ninguna logica de negocio, ruta ni permiso cambia.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

// PageHeader dibuja las migas (PageBreadcrumb → ShellContext → AuthContext → Firebase): solo para esta prueba se da una configuracion de Firebase ficticia (getAuth no abre red al inicializar).
process.env.NEXT_PUBLIC_FIREBASE_API_KEY ||= "test-api-key";
process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID ||= "test-project";

const { default: PageHeader } = await loadTsx("@/components/ui/PageHeader");
const { default: PageMeta } = await loadTsx("@/components/ui/PageMeta");
const { default: SubNav } = await loadTsx("@/components/ui/SubNav");
const { default: Toolbar } = await loadTsx("@/components/ui/Toolbar");
const { default: SectionCard } = await loadTsx("@/components/ui/SectionCard");
const { default: FormActions } = await loadTsx("@/components/ui/FormActions");
const { default: EmptyState } = await loadTsx("@/components/ui/EmptyState");
const { Database } = await import("lucide-react");

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");
const html = (element) => renderToStaticMarkup(element);

test("PageHeader: titulo (h1), estado junto al titulo, descripcion, datos y acciones, sin filete propio", () => {
  const markup = html(
    createElement(PageHeader, {
      title: "Vendedores",
      status: createElement("span", { "data-estado": true }, "Activo"),
      description: "Catalogo de vendedores",
      meta: createElement("p", { "data-meta": true }, "Tabla: vendedores"),
      actions: createElement("button", { type: "button" }, "Nuevo"),
    }),
  );

  // Encabezado compacto global: titulo, estado y descripcion en la barra (PageTitleBar); en el contenido, estado/descripcion solo donde la barra no los muestra.
  assert.match(markup, /^<div data-page-title="true" class="min-w-0">/);
  assert.doesNotMatch(markup, /border-b|pb-5/);
  assert.match(markup, /<h1[^>]*>Vendedores<\/h1><div class="hidden shrink-0 items-center gap-1\.5 sm:flex"><span data-estado="true">Activo<\/span>/);
  assert.match(markup, /<div class="flex flex-wrap items-center gap-1\.5 sm:hidden"><span data-estado="true">Activo<\/span>/);
  assert.match(markup, /Catalogo de vendedores/);
  assert.match(markup, /data-meta="true"/);
  assert.ok(markup.indexOf("Catalogo de vendedores") < markup.indexOf("data-meta"));
  assert.equal((markup.match(/<h1/g) ?? []).length, 1);
  assert.doesNotMatch(markup, /style=/);
});

test("PageHeader con navegacion contextual: la navegacion forma parte de la cabecera y dibuja su propia linea base", () => {
  const markup = html(createElement(PageHeader, { title: "Catalogo", nav: createElement("nav", { "data-nav": true }) }));

  assert.match(markup, /<\/h1><\/div><\/div><div class="space-y-3"><nav data-nav="true">/);
  assert.doesNotMatch(markup, /border-b border-line pb-5/);
  assert.doesNotMatch(markup, /<header[^>]*border-b/);
  assert.match(markup, /data-nav="true"/);
});

test("PageMeta: lista de definiciones con iconos decorativos, etiquetas solo para lectores y sin datos vacios", () => {
  const markup = html(
    createElement(PageMeta, {
      items: [
        { icon: Database, label: "Tabla", value: "vendedores" },
        { icon: Database, label: "Vacio", value: undefined },
        { icon: Database, label: "Cero", value: "" },
      ],
    }),
  );

  assert.match(markup, /<dl class="flex flex-wrap/);
  assert.match(markup, /<dt class="sr-only">Tabla<\/dt>/);
  assert.match(markup, /<svg[^>]*aria-hidden="true"/);
  assert.match(markup, /<dd[^>]*>vendedores<\/dd>/);
  assert.doesNotMatch(markup, /Vacio|Cero/);
  assert.equal(html(createElement(PageMeta, { items: [{ icon: Database, label: "X", value: null }] })), "");
});

test("SubNav: navegacion con nombre, enlaces reales, el actual con aria-current y desplazamiento horizontal sin partir etiquetas", () => {
  const markup = html(
    createElement(SubNav, {
      label: "Secciones del catalogo",
      items: [
        { label: "Registros", href: "/a", icon: Database, current: true },
        { label: "Campos", href: "/a/fields" },
      ],
    }),
  );

  assert.match(markup, /<nav aria-label="Secciones del catalogo" class="[^"]*overflow-x-auto/);
  assert.match(markup, /<a(?=[^>]*aria-current="page")(?=[^>]*href="\/a")/);
  assert.equal((markup.match(/aria-current="page"/g) ?? []).length, 1);
  assert.match(markup, /<a[^>]*href="\/a\/fields"/);
  assert.match(markup, /whitespace-nowrap/);
  assert.match(markup, /border-primary text-primary/);
});

test("Toolbar: role toolbar, filtros a la izquierda y acciones a la derecha; se parte en lineas (sin desbordes en movil)", () => {
  const markup = html(
    createElement(Toolbar, {
      ariaLabel: "Busqueda",
      start: createElement("input", { "data-busqueda": true }),
      end: createElement("button", { type: "button" }, "Nuevo registro"),
    }),
  );

  assert.match(markup, /role="toolbar" aria-label="Busqueda"/);
  assert.match(markup, /flex flex-wrap items-center justify-between/);
  assert.ok(markup.indexOf("data-busqueda") < markup.indexOf("Nuevo registro"));
  assert.doesNotMatch(html(createElement(Toolbar, { start: "x" })), /Nuevo registro/);
});

test("SectionCard: plana de dos columnas por omision, apilada con layout stack y con recuadro solo si es flush", () => {
  const split = html(createElement(SectionCard, { title: "Datos", description: "Explicacion" }, "contenido"));
  const stack = html(createElement(SectionCard, { title: "Datos", layout: "stack" }, "contenido"));
  const flush = html(createElement(SectionCard, { title: "Tabla", flush: true }, "contenido"));

  assert.match(split, /^<section class="[^"]*lg:grid-cols-\[15rem_minmax\(0,1fr\)\]/);
  assert.match(split, /border-t border-line/);
  assert.doesNotMatch(split, /rounded-lg/);
  assert.match(split, /<h2[^>]*>Datos<\/h2>/);
  assert.match(stack, /^<section class="space-y-4"/);
  assert.doesNotMatch(stack, /grid-cols/);
  assert.match(flush, /rounded-lg border border-line bg-surface/);
  assert.match(flush, /overflow-hidden/);
});

test("FormActions: primaria al final, apiladas a todo el ancho en movil y filete superior", () => {
  const markup = html(createElement(FormActions, null, createElement("button", null, "Cancelar"), createElement("button", null, "Guardar")));

  assert.match(markup, /flex flex-col-reverse gap-3 border-t border-line pt-5 sm:flex-row sm:items-center sm:justify-end/);
  assert.match(markup, /\[&amp;&gt;\*\]:w-full sm:\[&amp;&gt;\*\]:w-auto/);                          // el HTML escapa « & » y « > » dentro del atributo class
  assert.ok(markup.indexOf("Cancelar") < markup.indexOf("Guardar"));
});

test("EmptyState: icono Lucide decorativo, titulo, explicacion y acciones", () => {
  const markup = html(createElement(EmptyState, { icon: Database, title: "Sin datos", description: "Agrega el primero", action: createElement("a", { href: "/x" }, "Nuevo") }));

  assert.match(markup, /<svg[^>]*aria-hidden="true"/);
  assert.match(markup, /Sin datos/);
  assert.match(markup, /Agrega el primero/);
  assert.match(markup, /<a href="\/x">Nuevo<\/a>/);
});

// --- paginas -----------------------------------------------------------------------------------------------------------------------------

test("CatalogSubNav: Campos e Importar solo con las capacidades del rol (como el menu lateral) y rutas sin cambios", () => {
  const code = source("components/CatalogSubNav.tsx");

  assert.match(code, /if \(canViewFieldConfiguration\(role\)\) \{\s*items\.push\(\{ label: "Campos", href: `\$\{base\}\/fields`/);
  assert.match(code, /if \(canImportRecords\(role\)\) \{\s*items\.push\(\{ label: "Importar", href: `\$\{base\}\/import`/);
  assert.match(code, /const base = `\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalogId\}`;/);
  assert.match(code, /label: "Registros", href: base/);
});

test("registros, campos e importar comparten la cabecera plana con la navegacion contextual del catalogo", () => {
  const base = "app/organizations/[organizationId]/catalogs/[catalogId]";

  assert.match(source(`${base}/page.tsx`), /<CatalogSubNav organizationId=\{organizationId\} catalogId=\{catalogId\} current="records" \/>/);
  assert.match(source(`${base}/fields/page.tsx`), /<CatalogSubNav organizationId=\{organizationId\} catalogId=\{catalogId\} current="fields" \/>/);
  assert.match(source(`${base}/import/page.tsx`), /<CatalogSubNav organizationId=\{organizationId\} catalogId=\{catalogId\} current="import" \/>/);
});

test("records: la barra de filtros agrupa busqueda/filtros y chips; exportar + nuevo registro viven en el PageHeader", () => {
  const table = source("components/RecordsTable.tsx");
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(table, /<FilterBar\s+ariaLabel="Búsqueda y filtros de los registros"/);
  assert.doesNotMatch(table, /toolbarActions|<Toolbar/);
  assert.match(page, /actions=\{\s*showTable \? \(\s*<>\s*<ExportButton[\s\S]*?capability="WRITE_RECORDS">\s*<Link[\s\S]*?Nuevo registro/);
  // Una sola accion principal por zona: PageHeader (con la tabla visible) o CTA del estado vacio (sin tabla), nunca las dos a la vez.
  assert.equal((page.match(/Nuevo registro/g) ?? []).length, 2);                                     // PageHeader + estado vacio
});

test("la lista de campos no se anida en otra tarjeta (la tabla ya es su propio recuadro)", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.doesNotMatch(page, /<div className="p-4">\s*\{\/\*[^]*?<CatalogFieldsTable/);
  assert.match(page, /\) : \(\s*\/\*[^*]*\*\/\s*<CatalogFieldsTable/);
});

test("organizaciones y catalogos son tablas compactas con la accion de abrir y la accion destructiva separada", () => {
  const grid = source("components/OrganizationsGrid.tsx");
  const org = source("app/organizations/[organizationId]/page.tsx");

  assert.match(grid, /<table className=\{tableClass\} aria-label="Organizaciones">/);
  assert.doesNotMatch(grid, /grid gap-4 sm:grid-cols-2 xl:grid-cols-4/);
  assert.match(org, /<table className=\{tableClass\} aria-label="Catálogos">/);
  assert.doesNotMatch(org, /grid gap-4 sm:grid-cols-2 xl:grid-cols-3/);
  assert.match(org, /aria-label=\{`Abrir \$\{catalog\.nombre\}`\}/);
  assert.match(org, /<RowActionsMenu label=\{`Acciones de \$\{catalog\.nombre\}`\}>\s*<DeactivateCatalogButton catalogId=\{catalog\.catalogo_id\} asMenuItem \/>/);   // la destructiva va en el menu ⋮
});

test("catalogos inactivos y solicitudes explican la diferencia entre sus acciones y separan la destructiva", () => {
  const inactive = source("app/organizations/[organizationId]/catalogs/inactive/page.tsx");
  const requests = source("app/deletion-requests/page.tsx");

  assert.match(inactive, /Reactivar<\/strong> devuelve el catálogo a Catálogos de inmediato, sin pedir confirmación/);
  assert.match(inactive, /Borrar definitivamente<\/strong> solo registra una solicitud/);
  assert.match(inactive, /<ReactivateCatalogButton[\s\S]*?<RowActionsMenu[\s\S]*?<DeletionRequestControls[\s\S]*?asMenuItem/);   // Reactivar directa; la solicitud de borrado (destructiva) en el menu
  assert.doesNotMatch(inactive, /ConfirmDialog/);                                                    // Reactivar sigue sin confirmacion funcional
  assert.match(requests, /<th scope="col" className=\{thClass\}>Estado<\/th>/);
  assert.match(requests, /<Badge tone="warning">Pendiente<\/Badge>/);
});

test("todos los formularios cierran con FormActions y ninguno conserva la fila de botones a mano", () => {
  for (const name of ["NewCatalogForm", "DynamicRecordForm", "NewCatalogFieldForm", "EditCatalogFieldForm", "OrganizationForm", "ImportRecordsForm"]) {
    const code = source(`components/${name}.tsx`);

    assert.match(code, /import FormActions from "@\/components\/ui\/FormActions"/, name);
    assert.match(code, /<FormActions>/, name);
    assert.doesNotMatch(code, /<div className="flex justify-end gap-3">/, name);
  }
});

test("las paginas de formulario usan el ancho medio que necesita el diseno de dos columnas", () => {
  for (const path of [
    "app/organizations/new/page.tsx",
    "app/organizations/[organizationId]/edit/page.tsx",
    "app/organizations/[organizationId]/catalogs/new/page.tsx",
    "app/organizations/[organizationId]/catalogs/[catalogId]/fields/[campoId]/edit/page.tsx",
  ]) {
    assert.match(source(path), /<PageContainer medium>/, path);
  }
});

test("el flujo de importacion se presenta por pasos numerados", () => {
  const form = source("components/ImportRecordsForm.tsx");
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/import/page.tsx");

  assert.match(page, /title="1\. Revisa las columnas esperadas"/);
  assert.match(form, /title="2\. Sube el archivo"/);
  assert.match(form, /title="3\. Detectar duplicados \(opcional\)"/);
  assert.match(form, /<Stepper steps=\{\["Revisar y subir archivo", "Resultado"\]\}/);
});

test("sin estilos en linea nuevos ni cambios de rutas: las paginas rediseñadas solo usan clases de la paleta", () => {
  for (const path of [
    "components/ui/PageHeader.tsx",
    "components/ui/PageMeta.tsx",
    "components/ui/SubNav.tsx",
    "components/ui/Toolbar.tsx",
    "components/ui/SectionCard.tsx",
    "components/ui/FormActions.tsx",
    "components/CatalogSubNav.tsx",
    "components/OrganizationsGrid.tsx",
  ]) {
    assert.doesNotMatch(source(path), /style=\{\{|style="|#[0-9a-fA-F]{3,6}\b/, path);
  }
});
