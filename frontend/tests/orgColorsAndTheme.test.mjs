// Colores del icono de la organizacion, sidebar claro con pie fijo y tema claro/oscuro (`npm test`). Todo es presentacion/preferencia local: nada de permisos ni de backend.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  DEFAULT_ICON_BACKGROUND,
  DEFAULT_ICON_TEXT,
  isValidHex,
  normalizeHex,
  resolveIconColors,
} from "../src/lib/orgColors.ts";
import { THEME_BOOTSTRAP_SCRIPT, THEME_KEY, THEMES, applyTheme, parseTheme } from "../src/lib/theme.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

// --- colores del icono --------------------------------------------------------------------------------------------------------------

test("predeterminados: #EEEDF7 de fondo y #4F46A5 de letras", () => {
  assert.equal(DEFAULT_ICON_BACKGROUND, "#EEEDF7");
  assert.equal(DEFAULT_ICON_TEXT, "#4F46A5");
  assert.deepEqual(resolveIconColors({}), { background: "#EEEDF7", text: "#4F46A5" });
});

test("fondo y letras personalizados e independientes", () => {
  assert.deepEqual(resolveIconColors({ color_icono_fondo: "#C3002F", color_icono_texto: "#FFFFFF" }), { background: "#C3002F", text: "#FFFFFF" });
  assert.deepEqual(resolveIconColors({ color_icono_fondo: "#1F1F28" }), { background: "#1F1F28", text: "#4F46A5" });
  assert.deepEqual(resolveIconColors({ color_icono_texto: "#000000" }), { background: "#EEEDF7", text: "#000000" });
});

test("minusculas se normalizan a mayusculas", () => {
  assert.equal(normalizeHex("#c3002f"), "#C3002F");
  assert.deepEqual(resolveIconColors({ color_icono_fondo: "#c3002f", color_icono_texto: "#ffffff" }), { background: "#C3002F", text: "#FFFFFF" });
});

test("HEX invalido (nombres, rgb, #FFF, sin #, caracteres no hex, javascript:) usa el predeterminado", () => {
  for (const bad of ["red", "rgb(1,2,3)", "#FFF", "FFFFFF", "#GGGGGG", "javascript:alert(1)", "#FFFFFFF", " #FFFFFF", "", 5, {}]) {
    assert.equal(isValidHex(bad), false, String(bad));
    assert.equal(normalizeHex(bad), null, String(bad));
    assert.deepEqual(resolveIconColors({ color_icono_fondo: bad, color_icono_texto: bad }), { background: "#EEEDF7", text: "#4F46A5" }, String(bad));
  }
});

test("NULL, ausente o la organizacion entera ausente usan el predeterminado (las antiguas no se rompen)", () => {
  assert.deepEqual(resolveIconColors({ color_icono_fondo: null, color_icono_texto: null }), { background: "#EEEDF7", text: "#4F46A5" });
  assert.deepEqual(resolveIconColors(undefined), { background: "#EEEDF7", text: "#4F46A5" });
  assert.deepEqual(resolveIconColors(null), { background: "#EEEDF7", text: "#4F46A5" });
});

test("el avatar es UN componente compartido que aplica los colores sin atributo style= (la CSP de produccion los bloquea)", () => {
  const avatar = source("components/ui/OrgAvatar.tsx");

  assert.match(avatar, /resolveIconColors\(organization\)/);
  assert.match(avatar, /element\.style\.backgroundColor = colors\.background/);
  assert.match(avatar, /element\.style\.color = colors\.text/);
  assert.doesNotMatch(avatar, /style=\{/);
  assert.match(avatar, /initialsOf\(organization\.nombre\)/);                                          // las iniciales salen de la logica compartida
  assert.equal((source("components/shell/Sidebar.tsx") + source("lib/sidebarMenu.ts")).match(/function initialsOf/g)?.length, 1);
});

test("OrganizationsGrid y vista previa usan el mismo avatar con los colores de la organizacion (la marca del menu contraido ya es el isotipo oficial)", () => {
  assert.match(source("components/OrganizationsGrid.tsx"), /<OrgAvatar organization=\{organization\} size="lg" \/>/);
  assert.doesNotMatch(source("components/shell/Sidebar.tsx"), /OrgAvatar/);
  assert.match(source("components/OrganizationAppearanceFields.tsx"), /<OrgAvatar organization=\{\{ nombre: name \|\| "Organización", color_icono_fondo: preview\.background, color_icono_texto: preview\.text \}\} size="lg" \/>/);
});

test("los colores salen de GET /organizations ya existente y no se sustituyen en modo oscuro", () => {
  const shell = source("components/shell/ShellContext.tsx");
  const avatar = source("components/ui/OrgAvatar.tsx");

  assert.match(shell, /color_icono_fondo: o\.color_icono_fondo/);
  assert.match(shell, /`\$\{API_URL\}\/organizations`/);
  assert.doesNotMatch(avatar, /dark|theme/i);                                                          // la organizacion controla sus colores en ambos temas
});

test("Apariencia: selector de color + campo HEX sincronizados, vista previa, restablecer sin guardar", () => {
  const fields = source("components/OrganizationAppearanceFields.tsx");
  const form = source("components/OrganizationForm.tsx");

  assert.match(fields, /title="Apariencia"/);
  assert.match(fields, /type="color"/);
  assert.match(fields, /type="text"[\s\S]*?maxLength=\{7\}/);
  assert.match(fields, /label="Color del icono"/);
  assert.match(fields, /label="Color de las letras"/);
  assert.match(fields, /Vista previa/);
  assert.match(fields, /Restablecer colores/);
  assert.match(fields, /onBackgroundChange\(DEFAULT_ICON_BACKGROUND\);\s*onTextChange\(DEFAULT_ICON_TEXT\);/);
  assert.doesNotMatch(fields, /fetch\(|authFetch/);                                                    // restablecer solo cambia el formulario

  assert.match(form, /color_icono_fondo: background,\s*color_icono_texto: text,/);                     // viaja con el Guardar de siempre
  assert.match(form, /if \(!background \|\| !text\) \{\s*setError\(/);                                  // un HEX invalido no se envia
});

test("la edicion de los colores sigue siendo solo de quien edita la informacion general (SUPER_ADMIN)", () => {
  const settings = source("components/OrganizationSettings.tsx");

  assert.match(settings, /\{sections\.general && <OrganizationForm organization=\{organization\} \/>\}/);
  assert.match(source("lib/uiPermissions.ts"), /canEditOrganizationGeneral = \(role: Role \| null\) => role === "SUPER_ADMIN"/);
});

// --- sidebar claro, boton y pie ----------------------------------------------------------------------------------------------------------

test("AI DS e4f0568: sidebar con degradado #321D5C → #51368D en ambos temas, con tokens (no hex repetidos en componentes) e indicador Citron", () => {
  const css = source("app/globals.css");
  const sidebar = source("components/shell/Sidebar.tsx");
  const catalogs = source("components/shell/SidebarCatalogsMenu.tsx");

  assert.match(css, /--ai-sidebar-from: #321d5c;/);                                                    // extremos oficiales del degradado, tambien en el tema claro
  assert.match(css, /--ai-sidebar-to: #51368d;/);
  assert.match(css, /--ai-sidebar-item-active: rgb\(255 255 255 \/ 0\.16\);/);                           // activo: blanco 16 %
  assert.match(css, /--ai-sidebar-item-hover: rgb\(255 255 255 \/ 0\.08\);/);                            // hover: blanco 8 %
  assert.match(css, /linear-gradient\(to right, var\(--ai-sidebar-from\), var\(--ai-sidebar-to\)\)/);     // direccion horizontal del sistema
  assert.doesNotMatch(css, /#1c1c19;\s*\n\s*--ai-sidebar|#34304f|#2a2a26|#0b0b0a/);                       // sin los valores negros legados
  assert.match(sidebar, /bg-sidebar-gradient text-sidebar-fg/);
  assert.doesNotMatch(sidebar, /bg-brand-gradient|text-white|bg-white|#[0-9a-fA-F]{3,6}\b/);
  assert.doesNotMatch(catalogs, /text-white|bg-white|#[0-9a-fA-F]{3,6}\b/);

  // El item activo lleva la barra Citron de 3 px (nunca otro color) en la navegacion y en el submenu de catalogos.
  assert.match(sidebar, /before:w-\[3px\] before:rounded-full before:bg-accent/);
  assert.match(catalogs, /before:w-\[3px\] before:rounded-full before:bg-accent/);
  assert.doesNotMatch(sidebar + catalogs, /before:bg-primary/);
});

test("boton de contraer: vive en el Header (AI DS), no flota sobre el borde del menu, y SIEMPRE es el mismo elemento", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const topbar = source("components/shell/Topbar.tsx");

  assert.doesNotMatch(sidebar, /ToggleButton|-right-\[18px\]|top-\[76px\]|PanelLeft/);                 // sin el boton flotante legado
  assert.equal((topbar.match(/onClick=\{onToggleCollapsed\}/g) ?? []).length, 1);                     // una sola instancia: el foco se conserva
  assert.match(topbar, /"Expandir menú lateral" : "Colapsar menú lateral"/);
  assert.match(topbar, /aria-expanded=\{!collapsed\}/);
  assert.doesNotMatch(sidebar, /overflow-hidden border-r/);                                           // sin borde derecho: el sistema no lo define
  assert.doesNotMatch(source("components/shell/AppShell.tsx"), /h-screen shrink-0 overflow-hidden/);
});

test("pie fijo: Ajustes y Cerrar sesion fuera de la navegacion con scroll, tambien contraido", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const navEnd = sidebar.indexOf("</nav>");
  const footerStart = sidebar.indexOf("Pie fijo");

  assert.ok(footerStart > navEnd);                                                                    // el pie viene despues de </nav>, no dentro
  assert.match(sidebar, /min-h-0 flex-1 space-y-6 overflow-y-auto pb-6/);                              // solo la navegacion se desplaza
  assert.match(sidebar, /<FooterButton icon=\{Settings\} label="Ajustes" collapsed=\{collapsed\}/);
  assert.match(sidebar, /<FooterButton icon=\{LogOut\} label="Cerrar sesión" collapsed=\{collapsed\}/);
  assert.match(sidebar, /aria-label=\{collapsed \? label : undefined\}/);                              // contraido: icono con etiqueta accesible
  assert.match(sidebar, /data-tooltip=\{collapsed \? label : undefined\}/);                                   // y tooltip
  assert.match(sidebar, /\{!collapsed && <span className="truncate">\{label\}<\/span>\}/);
});

test("Cerrar sesion reutiliza el flujo existente de Firebase (signOut(auth)) sin autenticacion nueva", () => {
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /onClick=\{\(\) => requestLeave\(\(\) => void signOutSafely\(\(\) => signOut\(auth\)\)\)\}/);                // con cambios sin guardar pregunta antes
  assert.match(sidebar, /import \{ signOut \} from "firebase\/auth";/);
  assert.match(sidebar, /import \{ auth \} from "@\/lib\/firebase";/);
  assert.match(source("components/UserBadge.tsx"), /onClick=\{\(\) => requestLeave\(\(\) => void signOutSafely\(\(\) => signOut\(auth\)\)\)\}/);              // el mismo flujo que el menu de usuario
  assert.doesNotMatch(sidebar, /localStorage|sessionStorage|document\.cookie|getAuth|signInWith/);
});

test("el pie esta disponible para todo usuario autenticado y el drawer movil tambien lo lleva (sin modo de 68 px)", () => {
  const sidebar = source("components/shell/Sidebar.tsx");
  const shell = source("components/shell/AppShell.tsx");

  assert.doesNotMatch(sidebar.slice(sidebar.indexOf("Pie fijo")), /<Can|canManage|appUser|effectiveRole/);
  assert.match(shell, /<Sidebar onNavigate=\{closeDrawer\} \/>/);                                      // el drawer no recibe collapsed: siempre expandido
});

// --- tema -----------------------------------------------------------------------------------------------------------------------------------------

test("tema: claro por defecto y solo dos valores", () => {
  assert.deepEqual([...THEMES], ["light", "dark", "system"]);
  assert.equal(THEME_KEY, "catalog-manager-theme");

  for (const value of [null, undefined, "", "light", "auto", "DARK", "x"]) {
    assert.equal(parseTheme(value), "light", String(value));
  }

  assert.equal(parseTheme("dark"), "dark");
});

test("cambiar claro -> oscuro -> claro actualiza el atributo, persiste en localStorage y avisa", () => {
  const attrs = {};
  const stored = {};
  let notified = 0;
  const env = {
    root: { setAttribute: (name, value) => { attrs[name] = value; } },
    storage: { setItem: (key, value) => { stored[key] = value; } },
    notify: () => { notified += 1; },
  };

  applyTheme("dark", env);
  assert.deepEqual([attrs["data-theme"], stored[THEME_KEY], notified], ["dark", "dark", 1]);

  applyTheme("light", env);
  assert.deepEqual([attrs["data-theme"], stored[THEME_KEY], notified], ["light", "light", 2]);
});

test("sin almacenamiento (bloqueado o ausente) el tema cambia igual para la sesion", () => {
  const attrs = {};

  assert.doesNotThrow(() => applyTheme("dark", { root: { setAttribute: (n, v) => { attrs[n] = v; } }, storage: null, notify: () => {} }));
  assert.equal(attrs["data-theme"], "dark");
  assert.doesNotThrow(() => applyTheme("dark", { root: { setAttribute: () => {} }, storage: { setItem: () => { throw new Error("bloqueado"); } }, notify: () => {} }));
});

test("al recargar se restaura el tema guardado ANTES de pintar (script de arranque), sin destello", () => {
  const run = (stored, throws = false) => {
    const attrs = {};
    const localStorage = { getItem: (key) => { if (throws) throw new Error("bloqueado"); assert.equal(key, THEME_KEY); return stored; } };
    const document = { documentElement: { setAttribute: (name, value) => { attrs[name] = value; } } };

    new Function("localStorage", "document", THEME_BOOTSTRAP_SCRIPT)(localStorage, document);

    return attrs["data-theme"];
  };

  assert.equal(run("dark"), "dark");
  assert.equal(run("light"), "light");
  assert.equal(run(null), "light");
  assert.equal(run("otra-cosa"), "light");
  assert.equal(run(null, true), "light");                                                              // almacenamiento bloqueado: claro

  const layout = source("app/layout.tsx");

  assert.match(layout, /<script\s+nonce=\{nonce\}\s+dangerouslySetInnerHTML=\{\{ __html: THEME_BOOTSTRAP_SCRIPT \}\}/);   // con el nonce de la CSP
  assert.match(layout, /\(await headers\(\)\)\.get\("x-nonce"\)/);
  assert.match(layout, /suppressHydrationWarning/);
});

test("el tema es del navegador: no depende de la organizacion, no usa red ni se guarda en el servidor", () => {
  for (const path of ["lib/theme.ts", "lib/useTheme.ts", "components/shell/SettingsDialog.tsx"]) {
    assert.doesNotMatch(source(path), /organizacion_id|organizationId|useShell|fetch\(|authFetch|API_URL|apiGet/, path);   // ni organizacion ni red
  }
});

test("Ajustes solo contiene el tema (claro/oscuro) y abre desde el menu expandido y contraido", () => {
  const dialog = source("components/shell/SettingsDialog.tsx");
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(dialog, /title="Ajustes"/);
  assert.match(dialog, /Apariencia/);
  assert.match(dialog, /role="radiogroup"/);
  assert.match(dialog, /light: \{ label: "Claro", icon: Sun \}/);
  assert.match(dialog, /dark: \{ label: "Oscuro", icon: Moon \}/);
  assert.doesNotMatch(dialog, /perfil|notificaciones|idioma|seguridad|cuenta/i);                       // ninguna otra opcion
  assert.match(sidebar, /<FooterButton icon=\{Settings\} label="Ajustes" collapsed=\{collapsed\} haspopup/);
  assert.match(sidebar, /<SettingsDialog open=\{settingsOpen\}/);
});

test("el tema oscuro redefine tokens (no un dark: caotico) y no deja colores fijos en los componentes", () => {
  const css = source("app/globals.css");

  assert.match(css, /:root\[data-theme="dark"\] \{/);
  assert.match(css, /@custom-variant dark/);

  for (const token of ["--ai-background", "--ai-white", "--ai-black", "--ai-line", "--ai-primary-soft", "--ai-overlay", "--ai-hover"]) {
    assert.ok(css.split(':root[data-theme="dark"]')[1].includes(`${token}:`), `dark ${token}`);
  }

  // AI DS e4f0568: el menu lateral conserva el MISMO degradado en oscuro (el sistema no define otro): el bloque oscuro no redefine ningun token ai-sidebar-*.
  assert.doesNotMatch(css.split(':root[data-theme="dark"]')[1].split("@theme")[0], /--ai-sidebar/);

  for (const path of ["components/UserBadge.tsx", "components/shell/Topbar.tsx", "components/ui/Badge.tsx", "components/ui/table.ts", "components/ui/FormField.tsx", "components/ui/Modal.tsx", "components/ui/ConfirmDialog.tsx"]) {
    assert.doesNotMatch(source(path), /bg-gray-|border-zinc-|bg-ink\/|bg-white/, path);
  }
});

test("la preferencia de ancho (contraido) y la de tema son independientes y ambas solo locales", () => {
  assert.notEqual(THEME_KEY, "catalog-manager-sidebar-collapsed");
  assert.doesNotMatch(source("components/shell/AppShell.tsx"), /THEME_KEY|useTheme/);
});
