import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const { LAST_VIEW_TTL_MS, ownsSession, pickLastView } = await import("../src/lib/lastView.ts");

const view = (search) => ({ search, filters: [] });
const server = (search, seconds, state = "fresh") => ({ available: true, state, definition: state === "fresh" ? view(search) : null, age_seconds: seconds });

test("ultimo filtro entre equipos: gana el mas reciente; vencido o sin tabla cae a la copia local o a los predeterminados", () => {
  const now = 10 * LAST_VIEW_TTL_MS;
  const local = { state: "fresh", definition: view("local"), usedAt: now - 60_000 };

  assert.equal(pickLastView(local, server("otro equipo", 10), now).definition.search, "otro equipo");
  assert.equal(pickLastView(local, server("viejo", 600), now).definition.search, "local");
  assert.equal(pickLastView({ state: "none" }, server("otro equipo", 600), now).definition.search, "otro equipo");
  assert.equal(pickLastView({ state: "expired" }, server("", 4000, "expired"), now).state, "expired");
  assert.equal(pickLastView({ state: "none" }, server("", 4000, "expired"), now).state, "expired");
  assert.equal(pickLastView(local, { available: false, state: "none", definition: null, age_seconds: null }, now).definition.search, "local");
  assert.equal(pickLastView(local, null, now).definition.search, "local");
  assert.equal(pickLastView({ state: "none" }, null, now).state, "none");
});

test("Restablecer solo toca el catalogo consultado y no elimina conjuntos guardados", () => {
  const code = source("components/SavedFilters.tsx");
  const reset = code.slice(code.indexOf("function reset()"), code.indexOf("const resetButton"));

  assert.match(reset, /clearLastView\(browserStorage\(\), viewKey\)/);
  assert.doesNotMatch(reset, /DELETE|filter-sets|filter-default/);
});

test("exportacion rapida: en cada fila del listado, solo con el predeterminado; dentro del catalogo queda la personalizada", () => {
  const button = source("components/QuickExportButton.tsx");
  const page = source("app/organizations/[organizationId]/page.tsx");
  const inside = source("components/ExportButton.tsx");

  assert.match(button, /export\?format=xlsx&preset=default`/);
  assert.doesNotMatch(button, /ConfirmDialog|Modal|filters=|search=|columns=/);
  assert.match(button, /data-tooltip="Exportar a Excel \(filtros predeterminados\)"/);
  assert.equal(page.match(/<QuickExportButton catalogId=\{catalog\.catalogo_id\}/g).length, 2, "tarjeta movil y tabla");
  assert.doesNotMatch(inside, /Exportar a Excel|handleDownload\(true\)/);
});

test("desactivar y eliminar solo se ofrecen segun los permisos que devuelve el backend y advierten el alcance global", () => {
  const actions = source("components/access/UserLifecycleActions.tsx");

  assert.match(actions, /user\.puede_desactivar \?/);
  assert.match(actions, /user\.puede_eliminar \?/);
  assert.match(actions, /El cambio es global/);
  assert.match(actions, /aprobación de un SUPER_ADMIN/);
  assert.match(source("components/access/UserAccessDetail.tsx"), /<UserLifecycleActions/);
  assert.match(source("components/access/AccessManager.tsx"), /<UserLifecycleActions user=\{user\} onDone=\{onDone\} asMenuItem/);
});

test("alta: obligatorios salvo telefono y fotografia (la foto se agrega despues)", () => {
  const dialog = source("components/access/AddUserDialog.tsx");

  assert.match(dialog, /const missing = \[[\s\S]*?"nombre de usuario"[\s\S]*?"puesto"[\s\S]*?"organización"/);
  assert.doesNotMatch(dialog.slice(dialog.indexOf("const missing"), dialog.indexOf("async function handleSubmit")), /fotografía/);
  assert.doesNotMatch(dialog.slice(dialog.indexOf("const missing"), dialog.indexOf("async function handleSubmit")), /telefono/);
  assert.match(dialog, /\["Fotografía", foto \? "Incluida" : "Sin registrar"\]/);
  assert.match(dialog, /disabled=\{!email\.trim\(\) \|\| missing\.length > 0/);
});

test("reactivar usuario y rol de ADMIN solo con SUPER_ADMIN", () => {
  const actions = source("components/access/UserLifecycleActions.tsx");

  assert.match(actions, /user\.puede_reactivar \?/);
  assert.match(actions, /recupera el acceso/);
  assert.match(source("components/access/EditAccessDialog.tsx"), /user\.revocable !== false && \(/);
  assert.match(source("components/access/UserOrganizationAccessList.tsx"), /user\.revocable !== false && \(/);
  assert.match(source("components/RevokeRoleButton.tsx"), /rol === "ADMIN" && !appUser\?\.is_super_admin/);
});

test("cambio de cuenta con el catalogo abierto: la vista solo se envia con la sesion que la abrio", () => {
  assert.equal(ownsSession("uid-a", "uid-a"), true);
  assert.equal(ownsSession("uid-a", "uid-b"), false);
  assert.equal(ownsSession("uid-a", undefined), false);
  assert.equal(ownsSession(null, undefined), false);

  const component = source("components/SavedFilters.tsx");

  assert.equal(component.match(/writeServerView\(base, /g).length, 2);
  assert.equal(component.match(/if \(serverViewRef\.current && ownsSession\(ownerRef\.current, getUid\(\)\)\) \{\s+writeServerView\(/g).length, 2);
});
