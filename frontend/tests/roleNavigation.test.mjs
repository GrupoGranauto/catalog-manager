// Navegacion por alcance efectivo (`npm test`): acceso inicial, menu por organizacion, accesos rapidos y comprobacion de permisos durante la sesion. Nada de esto autoriza.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { SESSION_RECHECK_MS, entryDestination, entryNeeded, organizationAnalytics, organizationHome, sessionSignature, shouldRecheck, toggleOrganization } from "../src/lib/navigation.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

test("acceso inicial: una sola organizacion abre su Inicio (dashboard); con varias organizaciones no entra sola", () => {
  assert.equal(entryDestination(["o1"]), "/organizations/o1/dashboard");
  assert.equal(entryDestination(["o1", "o2"]), null);
  assert.equal(entryDestination([]), null);
  assert.equal(organizationHome("o1"), "/organizations/o1/dashboard");
  assert.equal(organizationAnalytics("o1"), "/organizations/o1/analytics");
});

test("solo se decide al abrir «/»: un enlace directo se respeta y SUPER_ADMIN conserva el inicio general", () => {
  assert.equal(entryNeeded("/", false), true);
  assert.equal(entryNeeded("/", true), false);
  assert.equal(entryNeeded("/organizations/o1/catalogs/c1", false), false);
  assert.equal(entryNeeded("/accesos", false), false);

  const gate = source("components/shell/EntryGate.tsx");

  assert.match(gate, /useState\(\(\) => entryNeeded\(/);                          // solo al montar: «Inicio» no redirige
  assert.match(gate, /router\.replace\(destination\)/);
  assert.match(source("components/shell/AppShell.tsx"), /<EntryGate>\{children\}<\/EntryGate>/);
});

test("menu: acordeon con una organizacion abierta a la vez; con una sola, su menu desde el inicio con los catalogos visibles", () => {
  assert.equal(toggleOrganization(null, "o1"), "o1");
  assert.equal(toggleOrganization("o1", "o2"), "o2");
  assert.equal(toggleOrganization("o1", "o1"), null);

  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /organizationIds\.length > 1 && !collapsed/);
  assert.match(sidebar, /organizationIds\.length === 1 \? organizationIds\[0\] : null/);
  assert.match(sidebar, /aria-expanded=\{expanded\}[\s\S]*?aria-controls=\{panelId\}/);
  assert.match(sidebar, /const role = effectiveRole\(appUser, organizationId\);/);  // cada organizacion con su propio rol
  assert.match(source("components/shell/SidebarCatalogsMenu.tsx"), /useState\(true\)/);
});

test("accesos rapidos del listado de catalogos: «Nuevo registro» solo con permiso de escritura y tabla valida, en tarjeta y en tabla", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");
  const links = page.match(/<Can organizationId=\{organizationId\} capability="WRITE_RECORDS">\s*\{catalog\.puede_capturar === true && \(\s*<Link href=\{newRecordHref\(organizationId, catalog\.catalogo_id, `\/organizations\/\$\{organizationId\}`\)\}/g) ?? [];

  assert.equal(links.length, 2);
  assert.match(page, /getCatalogs\(organizationId, true, true\)/);

  // La URL directa del alta aplica la misma condicion antes de dibujar el formulario.
  const capture = source("app/organizations/[organizationId]/catalogs/[catalogId]/new/page.tsx");

  assert.match(capture, /puede_capturar === true\)\) \{\s*redirect\(`\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalogId\}`\);/);
});

test("al volver con «Atrás» o «Adelante» la pagina se vuelve a pedir al servidor", () => {
  const sync = source("components/shell/SessionSync.tsx");

  assert.match(sync, /addEventListener\("popstate"/);
  assert.match(sync, /window\.setTimeout\(\(\) => router\.refresh\(\), 0\)/);
});

test("la firma de la sesion cambia con la persona o sus roles, no con el orden", () => {
  const roles = [{ organizacion_id: "o2", rol: "VIEWER" }, { organizacion_id: "o1", rol: "ADMIN" }];
  const base = sessionSignature({ usuario_id: "u1", roles });

  assert.equal(base, sessionSignature({ usuario_id: "u1", roles: [...roles].reverse() }));
  assert.notEqual(base, sessionSignature({ usuario_id: "u2", roles }));
  assert.notEqual(base, sessionSignature({ usuario_id: "u1", roles: roles.slice(1) }));
  assert.equal(sessionSignature(null), null);
});

test("los permisos se vuelven a comprobar como mucho una vez por minuto, sin expulsar a nadie por un fallo pasajero", () => {
  assert.equal(shouldRecheck(0, SESSION_RECHECK_MS), true);
  assert.equal(shouldRecheck(1000, 1000 + SESSION_RECHECK_MS - 1), false);

  const auth = source("context/AuthContext.tsx");

  assert.match(auth, /if \(periodic && response\.status !== 401 && response\.status !== 403\) \{\s*return;/);
  assert.match(auth, /\} catch \{\s*if \(periodic\) \{\s*return;/);
  assert.match(auth, /void verifyAccess\(current, true, true\)/);                    // silenciosa: no desmonta la aplicacion

  const sync = source("components/shell/SessionSync.tsx");

  assert.match(sync, /visibilitychange/);
  assert.match(sync, /router\.refresh\(\)/);
  assert.match(source("components/shell/ShellContext.tsx"), /response\.status === 403 \|\| response\.status === 404/);
});
