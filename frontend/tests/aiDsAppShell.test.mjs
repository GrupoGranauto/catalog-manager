// AI-DS-V1-MIGRATION-PHASE-1-APP-SHELL (`npm test`): el App Shell (Sidebar + Header + main) sigue el AI DS v1.0 vigente (GrupoGranauto/autoinsights-design-system @ e4f0568).
// Solo presentacion y estructura: rutas, permisos y llamadas al backend no cambian. La busqueda global del Header queda DIFERIDA por falta de funcionalidad (decision del Owner).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { roleDisplayName } from "../src/lib/sidebarMenu.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const css = source("app/globals.css");
const rootBlock = css.split(':root[data-theme="dark"]')[0];
const darkBlock = css.split(':root[data-theme="dark"]')[1].split("@theme")[0];
const shell = source("components/shell/AppShell.tsx");
const topbar = source("components/shell/Topbar.tsx");
const sidebar = source("components/shell/Sidebar.tsx");

// --- Sidebar: color, medidas y movimiento (tokens del sistema) -----------------------------------------------------------------------

test("Sidebar: degradado horizontal #321D5C → #51368D (e4f0568) igual en claro y oscuro, sin el negro legado", () => {
  assert.match(rootBlock, /--ai-sidebar-from: #321d5c;/);
  assert.match(rootBlock, /--ai-sidebar-to: #51368d;/);
  assert.match(css, /@utility bg-sidebar-gradient \{[\s\S]*?linear-gradient\(to right, var\(--ai-sidebar-from\), var\(--ai-sidebar-to\)\)/);
  assert.match(sidebar, /bg-sidebar-gradient/);
  assert.doesNotMatch(css, /#1c1c19;\s*\n\s*--ai-sidebar|--ai-sidebar: |#34304f|#0b0b0a/);                 // ni el fondo negro ni el activo legado
  assert.doesNotMatch(darkBlock, /--ai-sidebar/);                                                         // el oscuro no lo vuelve negro
});

test("Sidebar: 256 px expandido, 80 px colapsado, 64 px de Header y 300 ms, todos como tokens (sin px repetidos en los componentes)", () => {
  assert.match(rootBlock, /--ai-sidebar-expanded: 256px;/);
  assert.match(rootBlock, /--ai-sidebar-collapsed: 80px;/);
  assert.match(rootBlock, /--ai-header-height: 64px;/);
  assert.match(rootBlock, /--ai-duration-sidebar: 300ms;/);
  assert.match(rootBlock, /--ai-z-sidebar: 50;/);
  assert.match(shell, /duration-\(--ai-duration-sidebar\)/);
  assert.match(shell, /z-\(--ai-z-sidebar\)/);
  assert.match(topbar, /h-\(--ai-header-height\)/);
  assert.doesNotMatch(shell + sidebar, /\bw-60\b|\bw-\[68px\]|duration-200/);                             // sin los valores de 240 / 68 px ni la transicion legada
});

test("Sidebar: estados del sistema (hover blanco 8 %, activo blanco 16 % + barra Citron de 3 px) y texto con los tokens del sistema", () => {
  assert.match(rootBlock, /--ai-sidebar-item-hover: rgb\(255 255 255 \/ 0\.08\);/);
  assert.match(rootBlock, /--ai-sidebar-item-active: rgb\(255 255 255 \/ 0\.16\);/);
  assert.match(rootBlock, /--ai-sidebar-text: #e4def5;/);
  assert.match(rootBlock, /--ai-sidebar-text-muted: #c9bfea;/);
  assert.match(rootBlock, /--ai-sidebar-divider: rgb\(255 255 255 \/ 0\.16\);/);
  assert.match(css, /--color-sidebar-hover: var\(--ai-sidebar-item-hover\);/);
  assert.match(css, /--color-sidebar-active: var\(--ai-sidebar-item-active\);/);
  assert.match(sidebar, /bg-sidebar-active text-sidebar-active-fg before:absolute[^"]*before:w-\[3px\] before:rounded-full before:bg-accent/);
  assert.match(sidebar, /hover:bg-sidebar-hover hover:text-sidebar-fg/);
  assert.match(sidebar, /aria-current=\{item\.active \? "page" : undefined\}/);
});

test("Sidebar: foco visible blanco sobre el degradado y movimiento reducido sin transicion", () => {
  assert.match(css, /\[data-sidebar-surface\] :focus-visible \{\s*outline-color: var\(--ai-sidebar-text-active\);/);
  assert.match(sidebar, /data-sidebar-surface/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\)[\s\S]*transition-duration: 0\.01ms !important/);
});

// --- marca y usuario ----------------------------------------------------------------------------------------------------------------

test("marca: logo oficial blanco expandido e isotipo oficial blanco colapsado (assets, nunca texto ni iniciales)", () => {
  assert.match(sidebar, /<ThemedBrandMark className="w-9" onDark \/>/);
  assert.match(sidebar, /<BrandLogo organizationId=\{orgId\} organizationName=\{organizationName\} \/>/);
  assert.match(source("components/ui/ThemedBrandMark.tsx"), /\/brand\/auto-insights-icon-white\.png/);
  assert.doesNotMatch(sidebar, /OrgAvatar|initialsOf|>\s*CM\s*</);
});

test("usuario: avatar con el isotipo oficial (nunca iniciales) en el Header y al pie del menu; la foto propia solo desde blob: (sin remotas por la CSP)", () => {
  const avatar = source("components/ui/UserAvatar.tsx");
  const badge = source("components/UserBadge.tsx");
  const user = source("components/shell/SidebarUser.tsx");

  assert.match(avatar, /\/brand\/auto-insights-icon-white\.png/);
  assert.match(avatar, /bg-avatar/);
  assert.match(rootBlock, /--ai-avatar-bg: #493f91;/);
  assert.match(css, /--color-avatar: var\(--ai-avatar-bg\);/);
  assert.match(badge, /<UserAvatar \/>/);
  assert.doesNotMatch(badge, /charAt\(0\)|toUpperCase\(\)|initial/);                                       // sin la inicial del nombre
  assert.match(user, /<UserAvatar photo=\{profile\?\.foto\} \/>/);                                     // foto subida a Catalog Manager o isotipo
  assert.doesNotMatch(user, /charAt|initialsOf|photoURL/);                                                 // sin iniciales ni fotos remotas
  assert.match(sidebar, /<SidebarUser collapsed=\{collapsed\} \/>/);                                       // pie: divisor + usuario
  assert.match(sidebar, /border-t border-sidebar-line/);
  assert.doesNotMatch(source("components/shell/SidebarUser.tsx"), /authFetch|fetch\(/);                    // sin dependencia nueva de backend
});

test("rol del pie: solo etiqueta de presentacion", () => {
  assert.equal(roleDisplayName("SUPER_ADMIN"), "Super administrador");
  assert.equal(roleDisplayName("admin"), "Administrador");
  assert.equal(roleDisplayName("EDITOR"), "Editor");
  assert.equal(roleDisplayName("VIEWER"), "Solo lectura");
  assert.equal(roleDisplayName(null), "");
  assert.equal(roleDisplayName("otro"), "");
});

// --- Header ---------------------------------------------------------------------------------------------------------------------------

test("Header: 64 px, superficie con borde, sticky; el control del menu esta a la izquierda y el cajon movil se abre con ☰", () => {
  assert.match(topbar, /<header className="group\/topbar sticky top-0 z-30 flex h-\(--ai-header-height\) items-center justify-between gap-4 border-b border-line bg-surface px-4 lg:px-6">/);                          // encabezado compacto global: misma barra de 64 px
  assert.match(topbar, /aria-label="Abrir menú"/);
  assert.match(topbar, /aria-haspopup="dialog"/);
  assert.match(topbar, /<ThemedBrandMark className="w-8" \/>/);                                            // isotipo en movil (lg:hidden)
  assert.match(topbar, /className="flex shrink-0 rounded-md lg:hidden group-has-\[\[data-page-title\]\]\/topbar:hidden"/);   // en movil cede el sitio al titulo de la pagina
  assert.match(topbar, /hidden lg:inline-flex/);                                                           // el contraer/expandir solo en escritorio
  assert.match(source("components/UserBadge.tsx"), /hidden max-w-\[14rem\] truncate text-ink lg:block/);    // < 1024 px solo el avatar
});

test("Header: sin busqueda global ni controles decorativos (DIFERIDA POR FALTA DE FUNCIONALIDAD)", () => {
  assert.doesNotMatch(topbar, /type="search"|role="search"|<input|Buscar|Bell|Notificaciones|HelpCircle|CircleHelp/);
});

// --- App Shell: estructura semantica y accesibilidad -------------------------------------------------------------------------------

test("App Shell: Sidebar + Header + un unico <main id=main-content>, con enlace «Saltar al contenido» como primer elemento", () => {
  assert.match(shell, /<a\s+href="#main-content"/);
  assert.match(shell, />\s*Saltar al contenido\s*<\/a>/);
  assert.match(shell, /sr-only focus:not-sr-only/);                                                        // aparece al recibir el foco
  assert.ok(shell.indexOf("Saltar al contenido") < shell.indexOf('<aside\n          id="app-sidebar"'));    // antes que el menu
  assert.match(shell, /<main id="main-content" tabIndex=\{-1\}/);
  assert.equal((shell.match(/<main\b/g) ?? []).length, 1);

  // Un solo landmark main por pagina: el contenedor y la carga de pagina ya no lo duplican.
  assert.doesNotMatch(source("components/ui/PageContainer.tsx").replace(/^\/\/.*$/gm, ""), /<main\b/);
  assert.doesNotMatch(source("components/ui/PageLoading.tsx"), /<main\b/);

  assert.match(sidebar, /<nav\s+aria-label="Navegación principal"/);
  assert.match(topbar, /<header\b/);
});

test("cajon movil: dialogo modal con overlay, Escape, foco al abrir, Tab contenido, cuerpo sin scroll, contenido inert y foco devuelto al ☰", () => {
  assert.match(shell, /role="dialog" aria-modal="true" aria-label="Menú de navegación"/);
  assert.match(shell, /absolute inset-0 bg-overlay/);
  assert.match(shell, /w-70 max-w-\[85vw\]/);                                                              // 280 px
  assert.match(shell, /event\.key === "Escape"/);
  assert.match(shell, /event\.key !== "Tab"/);                                                             // atrapa el Tab dentro del cajon
  assert.match(shell, /document\.documentElement;[\s\S]*root\.classList\.add\("overflow-hidden"\)/);       // el cuerpo no se desplaza
  assert.match(shell, /root\.classList\.remove\("overflow-hidden"\)/);
  assert.match(shell, /inert=\{drawerOpen\}/);                                                             // el contenido de atras no recibe clics ni foco
  assert.match(shell, /function closeDrawer\(\) \{\s*setDrawerOpen\(false\);\s*\}/);
  assert.match(shell, /if \(wasDrawerOpen\.current\) \{\s*wasDrawerOpen\.current = false;\s*menuButtonRef\.current\?\.focus\(\);/);   // devuelve el foco al ☰ DESPUES de quitar `inert`
  assert.match(topbar, /ref=\{menuButtonRef\}/);
});

test("responsive: oculto bajo 1024 px (cajon), colapsado de 1024 a 1279 px y expandido desde 1280 px", () => {
  assert.match(shell, /hidden h-screen shrink-0 lg:block/);                                                // lg = 1024 px
  assert.match(source("lib/sidebarMenu.ts"), /SIDEBAR_AUTO_COLLAPSE_BELOW = 1280;/);
});

// --- alcance: sin estilos en linea, sin cambios de negocio ---------------------------------------------------------------------------

test("CSP intacta: el shell no usa estilos en linea ni scripts en linea", () => {
  for (const path of ["components/shell/AppShell.tsx", "components/shell/Topbar.tsx", "components/shell/Sidebar.tsx", "components/shell/SidebarUser.tsx", "components/ui/UserAvatar.tsx", "components/UserBadge.tsx"]) {
    assert.doesNotMatch(source(path), /style=\{|style="|dangerouslySetInnerHTML/, path);
  }

  // `lib/csp.ts` y `proxy.ts` no forman parte del alcance de este bloque (el diff local no los toca; se comprueba en la revision del commit).
});

test("alcance: el shell no llama al backend ni cambia rutas, permisos o roles", () => {
  assert.doesNotMatch(shell + topbar + source("components/shell/SidebarUser.tsx"), /fetch\(|authFetch|\/api\//);
  assert.match(sidebar, /canSeeAccessMenu\(appUser\)/);
  assert.match(sidebar, /canSeeDeletionRequests\(appUser\)/);
  assert.match(sidebar, /if \(appUser\?\.is_super_admin\) \{/);
  assert.match(sidebar, /signOut\(auth\)/);
});
