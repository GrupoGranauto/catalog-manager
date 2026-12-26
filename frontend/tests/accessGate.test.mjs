// Gate de acceso a la plataforma (frontend): modulo puro + comprobaciones sobre el codigo que lo usa (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  ACCESS_DENIED_MESSAGE,
  ACCESS_DENIED_PATH,
  ACCESS_NOT_AUTHORIZED,
  authView,
  CATALOG_ACCESS_DENIED,
  forbiddenKind,
  isAccessNotAuthorized,
  isAccessNotAuthorizedResponse,
  LOGIN_DENIED_PATH,
  shouldLeaveLogin,
} from "../src/lib/accessGate.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

const GATE_BODY = { detail: { code: ACCESS_NOT_AUTHORIZED, message: ACCESS_DENIED_MESSAGE } };

const state = (initialized, hasFirebaseUser, bootstrap) => ({ initialized, hasFirebaseUser, bootstrap });

// --- 403 de acceso vs 403 de recurso ---------------------------------------------------------------------------------

test("solo el 403 con ACCESS_NOT_AUTHORIZED es un rechazo de plataforma", () => {
  assert.equal(isAccessNotAuthorized(403, GATE_BODY), true);
});

test("un 403 de recurso (detalle de texto) NO es un rechazo de plataforma", () => {
  assert.equal(isAccessNotAuthorized(403, { detail: "No tienes permiso para esta accion en esta organizacion" }), false);
  assert.equal(isAccessNotAuthorized(403, { detail: { code: "OTHER" } }), false);
  assert.equal(isAccessNotAuthorized(403, null), false);
  assert.equal(isAccessNotAuthorized(403, "ACCESS_NOT_AUTHORIZED"), false);
});

test("otros estados nunca son un rechazo de plataforma, aunque lleven el codigo", () => {
  for (const status of [200, 401, 404, 500, 503]) {
    assert.equal(isAccessNotAuthorized(status, GATE_BODY), false, String(status));
  }
});

test("la respuesta se lee de una copia y la original sigue disponible", async () => {
  const response = new Response(JSON.stringify(GATE_BODY), { status: 403 });

  assert.equal(await isAccessNotAuthorizedResponse(response), true);
  assert.deepEqual(await response.json(), GATE_BODY);
});

test("un 403 de recurso o un cuerpo ilegible no sacan al usuario", async () => {
  assert.equal(await isAccessNotAuthorizedResponse(new Response(JSON.stringify({ detail: "No tienes permiso" }), { status: 403 })), false);
  assert.equal(await isAccessNotAuthorizedResponse(new Response("<html>", { status: 403 })), false);
  assert.equal(await isAccessNotAuthorizedResponse(new Response(JSON.stringify(GATE_BODY), { status: 401 })), false);
});

// --- que se renderiza ------------------------------------------------------------------------------------------------

test("AppShell/Sidebar/Organizaciones solo se montan con la vista app (autorizado)", () => {
  assert.equal(authView(state(true, true, "authorized")), "app");

  for (const [initialized, hasUser, bootstrap] of [
    [false, false, "checking"],
    [false, true, "checking"],
    [true, true, "checking"],
    [true, true, "denied"],
    [true, true, "error"],
    [true, false, "checking"],
    [true, false, "denied"],
  ]) {
    assert.notEqual(authView(state(initialized, hasUser, bootstrap)), "app", `${initialized}/${hasUser}/${bootstrap}`);
  }
});

test("autenticado por Firebase pero rechazado ve /login, no la aplicacion", () => {
  assert.equal(authView(state(true, true, "denied")), "login");
});

test("mientras se comprueba el acceso solo hay pantalla de carga", () => {
  assert.equal(authView(state(true, true, "checking")), "loading");
  assert.equal(authView(state(false, false, "checking")), "loading");
});

test("un fallo al verificar (5xx, red) no monta la aplicacion ni expulsa: ofrece reintentar", () => {
  assert.equal(authView(state(true, true, "error")), "error");
});

test("sin sesion de Firebase el destino es /login", () => {
  assert.equal(authView(state(true, false, "checking")), "login");
});

// --- sin bucle login -> / -> 403 -> login ----------------------------------------------------------------------------

test("/login solo sale hacia / cuando el usuario esta autorizado", () => {
  assert.equal(shouldLeaveLogin(state(true, true, "authorized")), true);

  for (const bootstrap of ["checking", "denied", "error"]) {
    assert.equal(shouldLeaveLogin(state(true, true, bootstrap)), false, bootstrap);
  }

  assert.equal(shouldLeaveLogin(state(true, false, "checking")), false);
  assert.equal(shouldLeaveLogin(state(false, false, "checking")), false);
});

test("si el servidor ya rechazo la cuenta (?acceso=denegado) /login nunca la envia a /", () => {
  assert.equal(shouldLeaveLogin(state(true, true, "authorized"), true), false);
});

test("secuencia completa de un usuario rechazado: nunca monta la app ni sale de /login", () => {
  const sequence = [
    state(false, false, "checking"),   // arranque
    state(true, true, "checking"),     // Google acepto; se consulta /auth/me
    state(true, true, "denied"),       // 403 ACCESS_NOT_AUTHORIZED
    state(true, false, "denied"),      // signOut de Firebase
  ];

  for (const step of sequence) {
    assert.notEqual(authView(step), "app");
    assert.equal(shouldLeaveLogin(step), false);
  }
});

test("el destino del servidor lleva ?acceso=denegado y es /login", () => {
  assert.equal(LOGIN_DENIED_PATH, "/login?acceso=denegado");
});

test("el mensaje para el usuario es el acordado y no revela detalles tecnicos", () => {
  assert.equal(ACCESS_DENIED_MESSAGE, "Tu cuenta no tiene acceso autorizado a Catalog Manager.");
  assert.doesNotMatch(ACCESS_DENIED_MESSAGE, /dataset|bigquery|project|ftp|sql|rol/i);
});

// --- el codigo que lo usa --------------------------------------------------------------------------------------------

test("RequireAuth monta AppShell solo desde authView === app y no usa la sesion de Firebase como autorizacion", () => {
  const code = source("components/RequireAuth.tsx");

  assert.match(code, /authView\(/);
  assert.match(code, /view !== "app"/);
  assert.match(code, /<AppShell>/);
  assert.doesNotMatch(code, /if \(!user\)\s*\{\s*return null;\s*\}\s*return <AppShell>/);
});

test("la pagina de login decide su salida con shouldLeaveLogin y no con la sesion de Firebase", () => {
  const code = source("app/login/page.tsx");

  assert.match(code, /shouldLeaveLogin\(/);
  assert.match(code, /ACCESS_DENIED_MESSAGE/);
  assert.doesNotMatch(code, /router\.push\("\/"\)/);
  assert.doesNotMatch(code, /if \(!loading && user\)/);
});

test("AuthContext distingue 401 y 403 de plataforma, y no cierra sesion por otros errores", () => {
  const code = source("context/AuthContext.tsx");

  assert.match(code, /response\.status === 401/);
  assert.match(code, /isAccessNotAuthorizedResponse\(response\)/);
  assert.match(code, /setBootstrap\("denied"\)/);
  assert.match(code, /setBootstrap\("error"\)/);
});

test("un rechazo de /api/session no pasa en silencio: llega al estado de error, visible tambien en /login", () => {
  const code = source("context/AuthContext.tsx");

  assert.match(code, /if \(!response\.ok\) \{\s*throw new Error\("No se pudo crear la sesion"\)/);
  assert.match(source("app/login/page.tsx"), /bootstrap === "error"[\s\S]{0,120}<Alert tone="danger"/);
});

test("el borrado de la sesion se comprueba y se reintenta una vez", () => {
  const code = source("context/AuthContext.tsx");

  assert.match(code, /method: "DELETE", keepalive: true/);
  assert.match(code, /!\(await remove\(\)\) && !\(await remove\(\)\)/);
});

test("authFetch solo expulsa ante el 403 de plataforma: un 403 de recurso devuelve la respuesta sin cerrar sesion", () => {
  const code = source("lib/authFetch.ts");

  assert.match(code, /isAccessNotAuthorizedResponse\(response\)/);
  assert.doesNotMatch(code, /response\.status === 403/);
  assert.equal((code.match(/signOut\(auth\)/g) ?? []).length, 1);
});

test("las paginas del servidor redirigen a /login?acceso=denegado antes de cargar datos", () => {
  const code = source("services/api.ts");

  assert.match(code, /isAccessNotAuthorizedResponse\(response\)/);
  assert.match(code, /redirect\(LOGIN_DENIED_PATH\)/);
  assert.ok(code.indexOf("LOGIN_DENIED_PATH)") < code.indexOf("return response.json()"));
});

// --- autorizacion por catalogo: 403 de catalogo vs 403 de plataforma ---------------------------------------------------

const CATALOG_BODY = { detail: { code: CATALOG_ACCESS_DENIED, message: "No tienes acceso a este catalogo" } };

test("CATALOG_ACCESS_DENIED no es ACCESS_NOT_AUTHORIZED: la sesion se mantiene", () => {
  assert.equal(CATALOG_ACCESS_DENIED, "CATALOG_ACCESS_DENIED");
  assert.notEqual(CATALOG_ACCESS_DENIED, ACCESS_NOT_AUTHORIZED);
  assert.equal(isAccessNotAuthorized(403, CATALOG_BODY), false);
});

test("forbiddenKind distingue plataforma, catalogo y recurso", () => {
  assert.equal(forbiddenKind(403, GATE_BODY), "platform");
  assert.equal(forbiddenKind(403, CATALOG_BODY), "catalog");
  assert.equal(forbiddenKind(403, { detail: "No tienes permiso para esta accion en esta organizacion" }), "resource");
  assert.equal(forbiddenKind(403, null), "resource");
  assert.equal(forbiddenKind(401, GATE_BODY), null);
  assert.equal(forbiddenKind(200, CATALOG_BODY), null);
});

test("solo el 403 de plataforma saca de Catalog Manager; el de catalogo y el de recurso mantienen la sesion", async () => {
  assert.equal(await isAccessNotAuthorizedResponse(new Response(JSON.stringify(GATE_BODY), { status: 403 })), true);
  assert.equal(await isAccessNotAuthorizedResponse(new Response(JSON.stringify(CATALOG_BODY), { status: 403 })), false);
  assert.equal(await isAccessNotAuthorizedResponse(new Response(JSON.stringify({ detail: "No tienes permiso" }), { status: 403 })), false);
});

test("una URL manual a un catalogo no autorizado termina en acceso denegado, sin sustituirlo por otro catalogo", () => {
  const code = source("services/api.ts");

  assert.equal(ACCESS_DENIED_PATH, "/acceso-denegado");
  assert.match(code, /response\.status === 403/);
  assert.match(code, /redirect\(ACCESS_DENIED_PATH\)/);
  assert.ok(code.indexOf("redirect(LOGIN_DENIED_PATH)") < code.indexOf("redirect(ACCESS_DENIED_PATH)"), "primero el 403 de plataforma");
  assert.ok(code.indexOf("redirect(ACCESS_DENIED_PATH)") < code.indexOf("return response.json()"));
  assert.doesNotMatch(code, /redirect\(`?\/organizations/);
});

test("la pagina de acceso denegado existe, muestra el mensaje y no cierra la sesion", () => {
  const page = source("app/acceso-denegado/page.tsx");

  assert.match(page, /Acceso denegado/);
  assert.doesNotMatch(page, /signOut/);
  assert.match(page, /href="\/"/);
});

test("el frontend renderiza lo que el backend envia: ningun filtrado de catalogos u organizaciones por rol", () => {
  const orgPage = source("app/organizations/[organizationId]/page.tsx");
  const grid = source("components/OrganizationsGrid.tsx");

  assert.match(orgPage, /response\.data\.map\(\(catalog: Catalog\)/);
  assert.doesNotMatch(orgPage, /allCatalogs|\.roles|appUser|catalog_grants|\.rol\b/);
  assert.doesNotMatch(grid, /\.roles|appUser|catalog_grants|\.rol\b/);

  for (const file of ["services/catalogs.ts", "services/organizations.ts", "context/AuthContext.tsx"]) {
    assert.doesNotMatch(source(file), /catalog_grants|allCatalogs/, file);
  }
});

test("el frontend no define una segunda matriz de autorizacion", () => {
  for (const file of ["lib/accessGate.ts", "components/RequireAuth.tsx", "app/login/page.tsx"]) {
    assert.doesNotMatch(source(file), /VIEWER|EDITOR|ROLE_PERMISSIONS/, file);
  }
});

test("authFetch ante un 403 de catalogo no cierra la sesion (solo el de plataforma emite el evento)", () => {
  const code = source("lib/authFetch.ts");

  assert.doesNotMatch(code, /CATALOG_ACCESS_DENIED/);
  assert.equal((code.match(/ACCESS_DENIED_EVENT/g) ?? []).length, 2);     // import + un unico dispatch
  assert.equal((code.match(/signOut\(auth\)/g) ?? []).length, 1);          // solo el 401
});
// --- Contraseña inicial -----------------------------------------------------------------------------
test("con la contraseña inicial no se monta la aplicación ni se sale de /login", () => {
  const pending = state(true, true, "password");

  assert.equal(authView(pending), "login");
  assert.equal(shouldLeaveLogin(pending), false);
});
