// Menu lateral: colapso, logo compacto y submenu de catalogos (`npm test`). Todo es presentacion: los permisos y los datos siguen siendo los del backend.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  SIDEBAR_COLLAPSED_KEY,
  SIDEBAR_COLLAPSED_WIDTH,
  SIDEBAR_EXPANDED_WIDTH,
  catalogHref,
  initialsOf,
  parseCollapsed,
  resolveCollapsed,
  serializeCollapsed,
  shouldAutoExpandCatalogs,
  toSidebarCatalogs,
} from "../src/lib/sidebarMenu.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

// --- preferencia de colapso -----------------------------------------------------------------------------------------------------

test("la preferencia de colapso es solo un valor de localStorage ('1' contraido, cualquier otra cosa expandido)", () => {
  assert.equal(SIDEBAR_COLLAPSED_KEY, "catalog-manager-sidebar-collapsed");
  assert.equal(parseCollapsed("1"), true);

  for (const value of ["0", "", null, undefined, "true", "x"]) {
    assert.equal(parseCollapsed(value), false);
  }

  assert.equal(parseCollapsed(serializeCollapsed(true)), true);
  assert.equal(parseCollapsed(serializeCollapsed(false)), false);
});

test("AI DS: sin preferencia guardada, de 1024 a 1279 px el menu arranca colapsado y desde 1280 expandido; una preferencia guardada manda siempre", () => {
  assert.equal(resolveCollapsed(null, 1279), true);
  assert.equal(resolveCollapsed(null, 1024), true);
  assert.equal(resolveCollapsed(undefined, 1100), true);
  assert.equal(resolveCollapsed(null, 1280), false);
  assert.equal(resolveCollapsed(null, 1440), false);

  assert.equal(resolveCollapsed("0", 1100), false);                                                    // eligio expandido
  assert.equal(resolveCollapsed("1", 1920), true);                                                     // eligio colapsado
  assert.equal(resolveCollapsed("basura", 1500), false);                                               // valor desconocido: decide el ancho

  const shell = source("components/shell/AppShell.tsx");

  assert.match(shell, /window\.addEventListener\("resize", onChange\)/);
  assert.match(shell, /resolveCollapsed\(window\.localStorage\.getItem\(SIDEBAR_COLLAPSED_KEY\), window\.innerWidth\)/);
});
test("anchos: expandido 256 px y contraido 80 px (tokens del AI DS), con transicion de 300 ms solo tras pulsar el control", () => {
  assert.equal(SIDEBAR_EXPANDED_WIDTH, "w-(--ai-sidebar-expanded)");                                    // 256 px (AI DS e4f0568)
  assert.equal(SIDEBAR_COLLAPSED_WIDTH, "w-(--ai-sidebar-collapsed)");                                  // 80 px

  const shell = source("components/shell/AppShell.tsx");

  assert.match(shell, /transition-\[width\] duration-\(--ai-duration-sidebar\) ease-in-out/);
  assert.match(shell, /useSyncExternalStore\(subscribeCollapsed, readCollapsed, \(\) => false\)/);   // el servidor siempre dibuja expandido
  assert.match(shell, /window\.localStorage\.setItem\(SIDEBAR_COLLAPSED_KEY/);
  assert.doesNotMatch(shell, /fetch\(|authFetch|\/api\//);                                           // nada de backend para la preferencia
});

test("escritorio: el control contrae/expande; el menu del movil (drawer) nunca se contrae", () => {
  const shell = source("components/shell/AppShell.tsx");
  const sidebar = source("components/shell/Sidebar.tsx");
  const topbar = source("components/shell/Topbar.tsx");

  assert.match(shell, /<Sidebar collapsed=\{collapsed\} \/>/);                                         // el control ya no vive en el menu
  assert.match(shell, /<Sidebar onNavigate=\{closeDrawer\} \/>/);                                       // el drawer no recibe collapsed
  assert.match(shell, /className=\{`sticky top-0 z-\(--ai-z-sidebar\) hidden h-screen shrink-0 lg:block/);   // el aside de escritorio sigue oculto bajo lg
  assert.match(shell, /onToggleCollapsed=\{toggleCollapsed\}/);                                         // el Header recibe el control
  // AI DS: el boton de contraer/expandir es del Header (a la izquierda), no un boton flotante del menu.
  // Ajuste del Owner (2026-12-04): icono PanelLeft sin flechas (no parece «regresar») y tooltip/nombre dinamicos.
  assert.match(topbar, /<PanelLeft className="h-5 w-5" aria-hidden="true" \/>/);
  assert.doesNotMatch(topbar, /PanelLeftClose|PanelLeftOpen|Arrow/);
  assert.match(topbar, /"Expandir menú lateral" : "Colapsar menú lateral"/);
  assert.match(topbar, /aria-label=\{toggleLabel\}\s+data-tooltip=\{toggleLabel\}/);
  assert.match(topbar, /aria-expanded=\{!collapsed\}/);
  assert.match(topbar, /aria-controls="app-sidebar"/);
  assert.doesNotMatch(sidebar, /PanelLeft|ToggleButton|onToggleCollapsed/);
  assert.doesNotMatch(sidebar, /localStorage|sessionStorage/);                                        // la preferencia vive en AppShell
});

test("contraido: isotipo oficial de Auto Insights (ni avatar «CM» ni el logo horizontal), iconos con tooltip y etiqueta accesible, sin textos", () => {
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /<ThemedBrandMark className="w-9" onDark \/>/);                                // el menu es negro en ambos temas: isotipo blanco
  assert.doesNotMatch(sidebar, /OrgAvatar|avatarOrganization/);                                         // sin avatar de iniciales en la marca
  assert.match(sidebar, /collapsed \? "flex-col items-center px-2 pb-4" : "justify-center px-4 pb-4"/);
  // UI-LOADERS-1: sin pendientes el nombre accesible es la etiqueta de siempre (navLabel); con pendientes la incluye junto al conteo.
  assert.match(sidebar, /const accessibleName = navLabel\(item\.label, item\.badge\);/);
  assert.match(sidebar, /aria-label=\{collapsed \|\| hasBadge \? accessibleName : undefined\}/);
  assert.match(sidebar, /data-tooltip=\{collapsed \|\| hasBadge \? accessibleName : undefined\}/);
  assert.match(sidebar, /\{!collapsed && <span className="truncate">\{item\.label\}<\/span>\}/);

  // El BrandLogo (logo horizontal) solo esta en la rama expandida.
  const collapsedBranch = sidebar.slice(sidebar.indexOf("{collapsed ? ("), sidebar.indexOf(") : ("));

  assert.doesNotMatch(collapsedBranch, /BrandLogo/);
  assert.equal(initialsOf("Granauto"), "GR");
  assert.equal(initialsOf("Del Bravo"), "DB");
  assert.equal(initialsOf("   "), "?");
});

test("el isotipo contraido usa los archivos oficiales claro/oscuro sin filtros, sin caja ni tooltip, y no toca el branding expandido", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const mark = source("components/ui/ThemedBrandMark.tsx").replace(/^\/\/.*$/gm, "");                   // sin comentarios
  const collapsedBranch = sidebar.slice(sidebar.indexOf("{collapsed ? ("), sidebar.indexOf(") : ("));

  assert.match(mark, /\/brand\/auto-insights-icon-purple\.png/);                                       // fondos claros
  assert.match(mark, /\/brand\/auto-insights-icon-white\.png/);                                        // fondos oscuros
  assert.match(mark, /dark:hidden/);
  assert.match(mark, /hidden h-auto \$\{className\} dark:block/);
  assert.doesNotMatch(mark, /\b(filter|invert|brightness|hue-rotate|shadow|rounded|border|ring)\b|\bbg-/);     // asset oficial tal cual, sin caja
  assert.match(mark, /alt="Auto Insights"/);
  assert.doesNotMatch(collapsedBranch, /title=|data-tooltip=|CM\b|Catalog Manager<\//);                              // sin tooltip ni texto visible
  assert.match(collapsedBranch, /aria-label="Catalog Manager, ir al inicio"/);                         // el enlace conserva su nombre accesible
  assert.match(sidebar, /<BrandLogo organizationId=\{orgId\} organizationName=\{organizationName\} \/>/);   // expandido intacto
  assert.match(sidebar, /text-sidebar-title">\s*Catalog Manager\s*<\/span>/);
});

test("expandido, el logo y CATALOG MANAGER van centrados en el sidebar (sin boton flotante que los desplace)", () => {
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /className="flex min-w-0 flex-col items-center"/);
  assert.match(sidebar, /pl-\[0\.25em\] text-center/);                                                  // compensa el espaciado de letras para centrar el texto
  assert.doesNotMatch(sidebar, /-right-\[18px\]|top-\[76px\]/);                                        // el boton flotante legado ya no existe
});

test("la marca queda fija y solo la navegacion se desplaza", () => {
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /className=\{`flex shrink-0 pt-5 \$\{/);
  assert.match(sidebar, /min-h-0 flex-1 space-y-6 overflow-y-auto pb-6/);
});

test("teclado: el boton de contraer del Header es un unico <button> en ambos estados, asi el foco no se pierde al contraer o expandir", () => {
  const topbar = source("components/shell/Topbar.tsx");

  assert.equal((topbar.match(/onClick=\{onToggleCollapsed\}/g) ?? []).length, 1);                     // una sola instancia: solo cambian el icono y la etiqueta
  assert.match(topbar, /<button\s+type="button"\s+onClick=\{onToggleCollapsed\}/);                    // un <button> nativo: Enter y Espacio funcionan
  assert.match(source("components/shell/SidebarCatalogsMenu.tsx"), /<button\s+type="button"\s+onClick=\{\(\) => setOpen/);
});

// --- logo compacto ------------------------------------------------------------------------------------------------------------------

test("logo del sidebar: compacto (no ocupa todo el ancho), TRANSPARENTE (sin caja, borde ni sombra) y object-contain", () => {
  const surface = source("components/ui/OrganizationLogoSurface.tsx");
  const sidebarVariant = surface.match(/VARIANTS[\s\S]*?sidebar: "([^"]+)"/)?.[1] ?? "";
  const sidebarSurface = surface.match(/SURFACES[\s\S]*?sidebar: ([^,]+),/)?.[1] ?? "";

  assert.match(sidebarVariant, /\bh-12\b/);
  assert.match(sidebarVariant, /\bw-fit\b/);
  assert.match(sidebarVariant, /max-w-\[10\.5rem\]/);                                                     // 168 px
  assert.doesNotMatch(sidebarVariant, /w-full|\bp[xy]?-\d|rounded|border|shadow|ring|bg-/);              // sin relleno, esquinas, borde, sombra ni fondo
  assert.equal(sidebarSurface, '""');                                                                     // la superficie del sidebar no aporta ninguna clase: queda transparente
  assert.match(surface, /object-contain/);
  assert.match(surface, /variant === "sidebar" \? "w-auto max-w-full" : "w-full"/);
  assert.doesNotMatch(surface, /bg-white|bg-surface|shadow|canvas|getImageData/);                         // sin fondos claros ni procesar la imagen

  // El sidebar (escritorio y drawer) usa la superficie compartida con la variante transparente.
  assert.match(source("components/shell/BrandLogo.tsx"), /variant="sidebar"/);
});

test("header, Identidad y vista previa de Configuracion conservan la superficie primary-soft; solo el sidebar es transparente", () => {
  const surface = source("components/ui/OrganizationLogoSurface.tsx");

  assert.match(surface, /const PALETTE_SURFACE = "border border-primary\/20 bg-primary-soft";/);

  for (const variant of ["header", "identity", "preview"]) {
    assert.match(surface, new RegExp(`SURFACES[\\s\\S]*?${variant}: PALETTE_SURFACE,`), variant);
  }

  assert.match(source("app/organizations/[organizationId]/page.tsx"), /variant="header"/);
  assert.match(source("app/organizations/[organizationId]/page.tsx"), /variant="identity"/);
  assert.match(source("components/OrganizationLogoManager.tsx"), /variant="preview"/);
  assert.doesNotMatch(source("components/OrganizationLogo.tsx") + source("components/OrganizationLogoManager.tsx"), /variant="sidebar"/);
});

// --- submenu de catalogos -----------------------------------------------------------------------------------------------------------

test("los catalogos del submenu conservan solo id y nombre, en el mismo orden", () => {
  const list = [
    { catalogo_id: "b", nombre: "Zeta", tabla_bigquery: "x", permite_imagenes: true },
    { catalogo_id: "a", nombre: "Alfa", descripcion: "d" },
  ];

  assert.deepEqual(toSidebarCatalogs(list), [
    { catalogo_id: "b", nombre: "Zeta" },
    { catalogo_id: "a", nombre: "Alfa" },
  ]);
  assert.deepEqual(toSidebarCatalogs([]), []);
});

test("cada catalogo enlaza a la misma ruta que su tarjeta", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.equal(catalogHref("org1", "cat9"), "/organizations/org1/catalogs/cat9");
  assert.match(page, /const href = `\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalog\.catalogo_id\}`;/);
  assert.match(source("components/shell/SidebarCatalogsMenu.tsx"), /href=\{catalogHref\(organizationId, catalog\.catalogo_id\)\}/);
});

test("la fila Catalogos conserva su ruta; el chevron solo despliega (con aria-expanded, aria-controls y aria-label)", () => {
  const menu = source("components/shell/SidebarCatalogsMenu.tsx");
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /label: "Catálogos",\s*href: orgBase,/);                                       // la ruta de siempre
  assert.match(menu, /<Link\s+href=\{href\}[\s\S]*?<span className="truncate">Catálogos<\/span>/);
  assert.match(menu, /aria-expanded=\{expanded\}/);
  assert.match(menu, /aria-controls=\{listId\}/);
  assert.match(menu, /"Ocultar catálogos" : "Mostrar catálogos"/);
  assert.match(menu, /<button\s+type="button"\s+onClick=\{\(\) => setOpen\(\(value\) => !value\)\}/);
  assert.match(menu, /rotate-180/);
  assert.match(menu, /transition-\[grid-template-rows,opacity\] duration-200/);
  assert.match(menu, /inert=\{!expanded\}/);                                                           // cerrado: sus enlaces no reciben foco
});

test("sin catalogos o con error de carga no hay submenu vacio ni chevron: solo la fila Catalogos", () => {
  const menu = source("components/shell/SidebarCatalogsMenu.tsx");

  assert.match(menu, /const hasChildren = catalogs\.length > 0;/);
  assert.match(menu, /\{hasChildren && \(\s*<button/);
  assert.match(menu, /\{hasChildren && \(\s*<div\s+id=\{listId\}/);
  assert.match(source("components/shell/Sidebar.tsx"), /catalogs=\{catalogs\[ownerId\] \?\? \[\]\}/);
});

test("catalogo activo resaltado y grupo desplegado automaticamente al entrar a la ruta de un catalogo", () => {
  const menu = source("components/shell/SidebarCatalogsMenu.tsx");

  assert.equal(shouldAutoExpandCatalogs("cat1"), true);
  assert.equal(shouldAutoExpandCatalogs(null), false);
  assert.match(menu, /const current = catalog\.catalogo_id === activeCatalogId;/);
  assert.match(menu, /aria-current=\{current \? "true" : undefined\}/);
  assert.match(menu, /if \(activeCatalogId !== seenCatalogId\) \{[\s\S]*?shouldAutoExpandCatalogs\(activeCatalogId\)[\s\S]*?setOpen\(true\)/);
  assert.match(menu, /bg-sidebar-active font-medium text-sidebar-active-fg/);
  assert.match(source("components/shell/Sidebar.tsx"), /activeCatalogId=\{ownerId === orgId \? catalogId : null\}/);   // el id sale de la URL (parseShellPath)
});

test("colapsado, Catalogos es solo el icono con tooltip y navega normalmente (sin hijos ni popovers)", () => {
  const menu = source("components/shell/SidebarCatalogsMenu.tsx");
  const collapsedBranch = menu.slice(menu.indexOf("if (collapsed) {"), menu.indexOf("return (\n    <div>"));

  assert.match(collapsedBranch, /aria-label="Catálogos"/);
  assert.match(collapsedBranch, /data-tooltip="Catálogos"/);
  assert.match(collapsedBranch, /<Link\s+href=\{href\}/);
  assert.doesNotMatch(collapsedBranch, /catalogs\.map|<button/);
});

// --- datos y permisos ------------------------------------------------------------------------------------------------------------

test("los catalogos salen de los datos ya disponibles; el unico respaldo es el MISMO endpoint existente, una vez y sin romper el menu", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const services = source("services/catalogs.ts");
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.match(page, /<SidebarCatalogsSync\s+organizationId=\{organizationId\}\s+catalogs=\{response\.data\.map\(/);   // la pagina publica lo que ya cargo
  const shell = source("components/shell/ShellContext.tsx");

  assert.match(sidebar, /const publishedByPage = visibleOrgId !== null && visibleOrgId === orgId && afterOrg\.length === 0;/);              // en la pagina de la organizacion no hay llamada extra
  assert.match(sidebar, /void refreshCatalogs\(visibleOrgId\);/);                                                   // el respaldo reutiliza la misma funcion del contexto
  assert.match(shell, /`\$\{API_URL\}\/catalogs\?organization_id=\$\{encodeURIComponent\(organizationId\)\}&activo=true`/);
  assert.match(services, /`\/catalogs\?organization_id=\$\{encodeURIComponent\(organizationId\)\}&activo=\$\{activo\}\$\{capture \? \"&capture=true\" : \"\"\}`/);   // misma ruta y parametros
  assert.match(shell, /\} catch \{\s*\/\/ Sin lectura el submenú conserva su lista/);                      // un fallo no rompe el menu
  assert.doesNotMatch(sidebar + shell, /activo=false/);                                                      // los inactivos no se mezclan
});

test("el submenu no decide permisos: usa los datos que el backend ya filtra y conserva las guardas de siempre", () => {
  const menu = source("components/shell/SidebarCatalogsMenu.tsx");
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.doesNotMatch(menu, /uiPermissions|useRole|<Can|canManage|isAdmin|is_super_admin|appUser|role/);
  assert.match(sidebar, /if \(canManageCatalog\(role\)\) \{\s*items\.push\(\{\s*label: "Catálogos inactivos"/);   // los inactivos siguen con su guarda
  assert.match(sidebar, /canViewFieldConfiguration\(effectiveRole\(appUser, orgId\)\)/);
  assert.match(sidebar, /canImportRecords\(effectiveRole\(appUser, orgId\)\)/);
  assert.match(sidebar, /canSeeAccessMenu\(appUser\)/);
  assert.match(sidebar, /if \(appUser\?\.is_super_admin\) \{/);
});

test("no se inventan endpoints ni se guarda nada en el servidor", () => {
  for (const path of ["components/shell/Sidebar.tsx", "components/shell/SidebarCatalogsMenu.tsx", "components/shell/AppShell.tsx", "lib/sidebarMenu.ts"]) {
    const code = source(path);

    assert.doesNotMatch(code, /method:\s*"(POST|PUT|PATCH|DELETE)"/, path);
  }
});

// --- reactivar un catalogo sincroniza el submenu ---------------------------------------------------------------------------------------

import { MSG_REACTIVATE_FAILED, reactivateCatalog } from "../src/lib/catalogReactivation.ts";

const okResponse = { ok: true, json: async () => ({}) };

test("reactivacion exitosa: una peticion de mutacion y un solo refresco del submenu, despues de la confirmacion", async () => {
  const events = [];

  await reactivateCatalog(
    async () => {
      events.push("send");

      return okResponse;
    },
    () => {
      events.push("refresh");
    }
  );

  assert.deepEqual(events, ["send", "refresh"]);                                                              // 1 + 1, en ese orden; sin bucles ni reintentos
});

test("reactivacion fallida: el submenu NO se refresca y el error del backend se conserva", async () => {
  let refreshed = 0;

  await assert.rejects(
    reactivateCatalog(async () => ({ ok: false, json: async () => ({ detail: "Catálogo no encontrado" }) }), () => { refreshed += 1; }),
    /Catálogo no encontrado/
  );
  await assert.rejects(
    reactivateCatalog(async () => ({ ok: false, json: async () => ({}) }), () => { refreshed += 1; }),
    new RegExp(MSG_REACTIVATE_FAILED)
  );
  await assert.rejects(reactivateCatalog(async () => { throw new Error("red caida"); }, () => { refreshed += 1; }), /red caida/);

  assert.equal(refreshed, 0);
});

test("si el refresco falla, la reactivacion sigue siendo correcta (sin lanzar ni revertir)", async () => {
  await assert.doesNotReject(reactivateCatalog(async () => okResponse, async () => { throw new Error("refresco fallido"); }));
  await assert.doesNotReject(reactivateCatalog(async () => okResponse, () => { throw new Error("refresco fallido"); }));
});

test("el boton Reactivar usa la misma ruta de siempre y el refresco existente del contexto (sin optimistic update ni endpoint nuevo)", () => {
  const button = source("components/ReactivateCatalogButton.tsx");
  const shell = source("components/shell/ShellContext.tsx");

  assert.match(button, /authFetch\(`\$\{API_URL\}\/catalogs\/\$\{catalogId\}\/reactivate`, \{\s*method: "POST",\s*\}\)/);
  // UI-LOADERS-1: la misma funcion, ahora dentro de la accion protegida contra doble envio; la recarga de la lista sigue pendiente (loader) hasta que llegan los datos.
  assert.match(button, /run\(\(\) =>\s*reactivateCatalog\(/);
  assert.match(button, /refreshCatalogs\(organizationId\)/);
  assert.match(button, /useRefreshPending\(\)/);
  // FIX-3: el refresco se pide SOLO tras la confirmacion del backend, a traves de la operacion que retiene el turno hasta ver la lista nueva.
  assert.match(button, /send: sendReactivation, onConfirmed: refresh \}\);/);
  assert.doesNotMatch(button, /setCatalogs/);                                                                // el backend es la fuente de verdad: nada se inserta a mano
  assert.match(shell, /refreshCatalogs: \(organizationId: string\) => Promise<void>/);
});
