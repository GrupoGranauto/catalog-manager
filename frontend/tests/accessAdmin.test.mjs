// Administracion global de accesos (/accesos): reglas de presentacion (modulo puro) y comprobaciones sobre el codigo (`npm test`).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  ASSIGNABLE_ROLES,
  DEBOUNCE_MS,
  MSG_LAST_ADMIN,
  MSG_NO_CATALOGS,
  buildUsersQuery,
  canSeeAccessMenu,
  catalogSummary,
  needsCatalogs,
  parseApiError,
  roleChangeNeedsCatalogs,
  toggleId,
  validateGrant,
  validateRoleChange,
} from "../src/lib/accessAdmin.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const ACCESS_FILES = [
  "lib/accessAdmin.ts",
  "services/access.ts",
  "app/accesos/page.tsx",
  "app/accesos/[userId]/page.tsx",
  "components/access/AccessDenied.tsx",
  "components/access/AccessManager.tsx",
  "components/access/AddUserDialog.tsx",
  "components/access/CatalogPicker.tsx",
  "components/access/EditAccessDialog.tsx",
  "components/access/GrantAccessDialog.tsx",
  "components/access/UserAccessDetail.tsx",
  "components/access/UserOrganizationAccessList.tsx",
  "components/access/AccessPanel.tsx",
];

// --- menu: quien ve "Accesos" ----------------------------------------------------------------------------------------------

test("VIEWER y EDITOR no ven Accesos; ADMIN y SUPER_ADMIN si (segun lo que informa el backend)", () => {
  assert.equal(canSeeAccessMenu({ can_manage_access: false }), false);     // VIEWER / EDITOR
  assert.equal(canSeeAccessMenu({}), false);
  assert.equal(canSeeAccessMenu(null), false);
  assert.equal(canSeeAccessMenu(undefined), false);
  assert.equal(canSeeAccessMenu({ can_manage_access: true }), true);       // ADMIN / SUPER_ADMIN
});

test("el menu solo acepta el booleano exacto del backend, nunca valores parecidos", () => {
  for (const value of ["true", 1, "ADMIN", {}]) {
    assert.equal(canSeeAccessMenu({ can_manage_access: value }), false);
  }
});

test("Configuración decide Accesos con canSeeAccessMenu y no con roles escritos en el frontend", () => {
  const code = source("components/shell/ConfigDialog.tsx");

  assert.match(code, /canSeeAccessMenu\(appUser\) \? \[\{ id: "accesos"/);
  assert.match(code, /canSeeDeletionRequests\(appUser\) \? \[\{ id: "solicitudes"/);
  assert.doesNotMatch(code, /"ADMIN"|"VIEWER"|"EDITOR"|is_super_admin/);
  assert.doesNotMatch(source("components/shell/Sidebar.tsx"), /href: "\/accesos"|href: "\/deletion-requests"/);   // la barra lateral ya no los lista
});

test("por URL manual un VIEWER/EDITOR ve acceso denegado sin llamar al backend", () => {
  // La lista y la pagina de cada usuario comparten la misma guarda.
  for (const file of ["components/access/AccessManager.tsx", "components/access/UserAccessDetail.tsx"]) {
    const code = source(file);

    assert.match(code, /const allowed = canSeeAccessMenu\(appUser\)/, file);
    assert.match(code, /if \(!allowed \|\| denied\) \{\s*return <AccessDenied \/>;/, file);
    assert.match(code, /if \(!allowed \|\| denied\) \{\s*return;/, file);              // sin permiso no se piden ni la lista ni el usuario
    assert.match(code, /err\.status === 403/, file);                                   // y un 403 del backend tambien lo muestra
    assert.doesNotMatch(code, /signOut/, file);                                        // un 403 de /access no cierra la sesion
  }

  assert.match(source("components/access/UserAccessDetail.tsx"), /if \(!allowed\) \{\s*return;/);   // tampoco se piden las opciones
});

test("AuthContext conoce can_manage_access como dato del backend", () => {
  assert.match(source("context/AuthContext.tsx"), /can_manage_access\?: boolean/);
});

// --- roles concedibles -------------------------------------------------------------------------------------------------------

test("los selectores solo ofrecen VIEWER, EDITOR y ADMIN: SUPER_ADMIN nunca", () => {
  assert.deepEqual([...ASSIGNABLE_ROLES], ["VIEWER", "EDITOR", "ADMIN"]);

  // Ningun selector, constante ni valor enviado lleva SUPER_ADMIN (el texto explicativo del aviso al SUPER_ADMIN no cuenta).
  for (const file of ACCESS_FILES) {
    assert.doesNotMatch(source(file), /"SUPER_ADMIN"|'SUPER_ADMIN'|value=\{?"?SUPER_ADMIN|<option[^>]*SUPER_ADMIN/, file);
  }

  assert.match(source("components/access/GrantAccessDialog.tsx"), /ASSIGNABLE_ROLES\.map/);
  assert.match(source("components/access/EditAccessDialog.tsx"), /ASSIGNABLE_ROLES\.map/);
  assert.doesNotMatch(source("components/access/AccessManager.tsx"), /ASSIGNABLE_ROLES/);      // la lista ya no filtra por rol
});

test("validateGrant: VIEWER/EDITOR exigen al menos un catalogo; ADMIN ninguno", () => {
  for (const rol of ["VIEWER", "EDITOR"]) {
    assert.ok(validateGrant({ rol, catalogIds: [] }));
    assert.equal(validateGrant({ rol, catalogIds: ["c1"] }), null);
    assert.equal(validateGrant({ rol, catalogIds: ["c1", "c2"] }), null);
  }

  assert.equal(validateGrant({ rol: "ADMIN", catalogIds: [] }), null);
  assert.ok(validateGrant({ rol: "ADMIN", catalogIds: ["c1"] }));
  assert.ok(validateGrant({ rol: "SUPER_ADMIN", catalogIds: [] }));
  assert.ok(validateGrant({ rol: "", catalogIds: [] }));
});

test("needsCatalogs solo para VIEWER y EDITOR", () => {
  assert.deepEqual(["VIEWER", "EDITOR", "ADMIN", "SUPER_ADMIN"].map(needsCatalogs), [true, true, false, false]);
});

// --- cambio de rol -----------------------------------------------------------------------------------------------------------

test("cambios de rol: VIEWER <-> EDITOR sin catalogos; a ADMIN sin catalogos; de ADMIN a VIEWER/EDITOR con al menos uno", () => {
  assert.equal(validateRoleChange({ from: "VIEWER", to: "EDITOR", catalogIds: [] }), null);
  assert.equal(validateRoleChange({ from: "EDITOR", to: "VIEWER", catalogIds: [] }), null);
  assert.equal(validateRoleChange({ from: "VIEWER", to: "ADMIN", catalogIds: [] }), null);
  assert.equal(validateRoleChange({ from: "EDITOR", to: "ADMIN", catalogIds: [] }), null);

  for (const to of ["VIEWER", "EDITOR"]) {
    assert.ok(validateRoleChange({ from: "ADMIN", to, catalogIds: [] }), "ADMIN no hereda todos los catalogos");
    assert.equal(validateRoleChange({ from: "ADMIN", to, catalogIds: ["c1"] }), null);
  }
});

test("mismo rol o rol invalido no se envian", () => {
  assert.ok(validateRoleChange({ from: "VIEWER", to: "VIEWER", catalogIds: [] }));
  assert.ok(validateRoleChange({ from: "VIEWER", to: "SUPER_ADMIN", catalogIds: [] }));
});

test("el selector de catalogos de un cambio solo aparece al pasar de ADMIN a VIEWER/EDITOR", () => {
  assert.equal(roleChangeNeedsCatalogs("ADMIN", "VIEWER"), true);
  assert.equal(roleChangeNeedsCatalogs("ADMIN", "EDITOR"), true);
  assert.equal(roleChangeNeedsCatalogs("VIEWER", "EDITOR"), false);
  assert.equal(roleChangeNeedsCatalogs("EDITOR", "ADMIN"), false);
});

// --- selector de catalogos ---------------------------------------------------------------------------------------------------

test("toggleId agrega y quita sin duplicar ni mutar", () => {
  const base = ["a"];

  assert.deepEqual(toggleId(base, "b"), ["a", "b"]);
  assert.deepEqual(toggleId(["a", "b"], "a"), ["b"]);
  assert.deepEqual(base, ["a"]);
});

test("el selector muestra los catalogos que dio el backend para la organizacion elegida y marca los ya asignados sin permitir duplicarlos", () => {
  const picker = source("components/access/CatalogPicker.tsx");
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(picker, /catalogs\.map/);
  assert.match(picker, /disabled=\{assigned\}/);
  assert.match(grant, /catalogs=\{org\.catalogs\}/);                              // los catalogos de CADA organizacion, los que dio el backend
  assert.equal((grant.match(/clearCatalogs\(previous\)/g) ?? []).length, 1);     // al cambiar de rol se limpia la seleccion (quitar una organizacion limpia solo la suya)
  assert.match(grant, /Todos los catálogos de cada organización seleccionada/);  // ADMIN: sin selector individual
});

test("el alta ofrece solo las organizaciones que el backend devolvio, menos donde ya tiene acceso", () => {
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(grant, /options\.organizations\.filter\(\(org\) => !excludeOrganizationIds\.includes\(org\.organizacion_id\)\)/);
  assert.doesNotMatch(grant, /roles|is_super_admin|appUser/);
});

test("un ADMIN solo ve las organizaciones administrables: la pagina del usuario usa /access/options, sin lista propia", () => {
  const detail = source("components/access/UserAccessDetail.tsx");
  const list = source("components/access/UserOrganizationAccessList.tsx");

  assert.match(detail, /getAccessOptions\(\)/);
  assert.match(detail, /options=\{options\}/);
  assert.match(list, /options\.organizations\.filter/);
  assert.doesNotMatch(detail + list + source("components/access/AccessManager.tsx"), /appUser\??\.roles|getOrganizations/);
});

// --- busqueda y filtros ------------------------------------------------------------------------------------------------------

test("buildUsersQuery solo envia los filtros con valor", () => {
  assert.equal(buildUsersQuery({}), "page_size=25");
  assert.equal(buildUsersQuery({ search: "  ana  " }), "search=ana&page_size=25");
  assert.equal(
    buildUsersQuery({ search: "ana", organizationId: "o1", rol: "VIEWER", estado: "activo", page: 3, pageSize: 10 }),
    "search=ana&organization_id=o1&rol=VIEWER&estado=activo&page=3&page_size=10"
  );
  assert.equal(buildUsersQuery({ page: 1 }), "page_size=25");
  assert.equal(buildUsersQuery({ search: "x".repeat(300) }).length < 200, true);
});

test("buildUsersQuery codifica lo escrito por el usuario", () => {
  assert.equal(buildUsersQuery({ search: "a&b=c" }), "search=a%26b%3Dc&page_size=25");
});

test("la busqueda usa debounce: la lista se pide con el texto ya estable, no con cada tecla", () => {
  const code = source("components/access/AccessManager.tsx");

  assert.ok(DEBOUNCE_MS >= 200 && DEBOUNCE_MS <= 600);
  assert.match(code, /setTimeout\(/);
  assert.match(code, /DEBOUNCE_MS/);
  assert.match(code, /clearTimeout\(timer\)/);
  assert.match(code, /getAccessUsers\(\{ search, estado, page \}/);                          // `search`, no `searchInput`
  assert.doesNotMatch(code, /getAccessUsers\(\{ search: searchInput/);
});

test("la lista se pagina en el servidor y se cancela la peticion anterior", () => {
  const code = source("components/access/AccessManager.tsx");

  assert.match(code, /TableFooter/);                                                                       // el pie de tabla usa Pagination
  assert.match(code, /new AbortController\(\)/);
  assert.match(code, /controller\.abort\(\)/);
});

test("la barra solo ofrece busqueda y el estado del USUARIO: ya no hay filtros por organizacion ni rol", () => {
  const code = source("components/access/AccessManager.tsx");

  for (const label of ["Filtrar por estado", "Buscar por nombre o correo"]) {
    assert.ok(code.includes(label), label);
  }

  for (const gone of ["Filtrar por organización", "Filtrar por rol", "Todas las organizaciones", "Todos los roles"]) {
    assert.ok(!code.includes(gone), gone);
  }
});

test("los usuarios sin organizacion se ven con 0 organizaciones y se configuran como cualquier otro", () => {
  const manager = source("components/access/AccessManager.tsx");
  const list = source("components/access/UserOrganizationAccessList.tsx");

  assert.doesNotMatch(manager, /Conceder acceso|sin_organizacion|\[null\]/);                 // la tabla ya no tiene un flujo distinto de conceder acceso
  assert.match(manager, /organizationCountLabel\(organizationCount\(user\)\)/);              // 0 organizaciones, 1 organización, n organizaciones
  assert.match(list, /Este usuario todavía no tiene organizaciones asignadas\./);
  assert.match(list, /Agregar organización/);
});

// --- resumen de catalogos ----------------------------------------------------------------------------------------------------

test("catalogSummary: Todos, Sin catalogos, nombres o conteo", () => {
  const c = (nombre) => ({ catalogo_id: nombre, nombre });

  assert.equal(catalogSummary({ all_catalogs: true, catalogs: [], catalog_count: 0 }), "Todos");
  assert.equal(catalogSummary({ all_catalogs: false, catalogs: [], catalog_count: 0 }), MSG_NO_CATALOGS);
  assert.equal(MSG_NO_CATALOGS, "Sin catálogos asignados");
  assert.equal(catalogSummary({ all_catalogs: false, catalogs: [c("Personal")], catalog_count: 1 }), "Personal");
  assert.equal(catalogSummary({ all_catalogs: false, catalogs: [c("Personal"), c("Vacaciones")], catalog_count: 2 }), "Personal, Vacaciones");
  assert.equal(catalogSummary({ all_catalogs: false, catalogs: [c("a"), c("b"), c("c")], catalog_count: 3 }), "3 asignados");
});

test("quien no tiene catalogos se muestra como sin acceso efectivo, no como si tuviera acceso", () => {
  const code = source("components/access/UserOrganizationAccessList.tsx");

  assert.match(code, /assignment\.effective/);
  assert.match(code, /MSG_NO_CATALOGS/);
});

// --- errores -----------------------------------------------------------------------------------------------------------------

test("parseApiError entiende texto, {code, message} y errores de validacion", () => {
  assert.deepEqual(parseApiError(400, { detail: "Rol no soportado" }, "x"), { code: null, message: "Rol no soportado", requiresConfirmation: false });
  assert.deepEqual(
    parseApiError(409, { detail: { code: "LAST_ADMIN", message: MSG_LAST_ADMIN, requires_confirmation: true } }, "x"),
    { code: "LAST_ADMIN", message: MSG_LAST_ADMIN, requiresConfirmation: true }
  );
  assert.equal(parseApiError(409, { detail: { code: "LAST_ADMIN", message: MSG_LAST_ADMIN, requires_confirmation: false } }, "x").requiresConfirmation, false);
  assert.equal(parseApiError(422, { detail: [{ loc: ["body"] }] }, "x").code, "VALIDATION");
  assert.equal(parseApiError(500, null, "x").message, "Ocurrió un error inesperado. Intenta de nuevo.");
  assert.equal(parseApiError(404, null, "No se encontro").message, "No se encontro");
  assert.equal(parseApiError(403, { detail: { code: "ACCESS_ADMIN_REQUIRED" } }, "fallback").message, "fallback");
});

test("el mensaje del ultimo administrador es el acordado", () => {
  assert.equal(MSG_LAST_ADMIN, "La organización debe conservar al menos un administrador.");
});

test("el estado de error de la lista permite reintentar y los errores de las acciones se muestran en el dialogo", () => {
  assert.match(source("components/access/AccessManager.tsx"), /Reintentar/);
  assert.match(source("components/access/AccessManager.tsx"), /role="alert"/);
  assert.match(source("components/access/EditAccessDialog.tsx"), /role="alert"|<Alert tone="danger"/);
  assert.match(source("components/access/GrantAccessDialog.tsx"), /role="alert"|<Alert tone="danger"/);
  assert.match(source("components/access/AddUserDialog.tsx"), /role="alert"|<Alert tone="danger"/);
});

// --- acciones y confirmaciones -----------------------------------------------------------------------------------------------

test("el servicio usa las rutas /access y los metodos acordados, siempre con authFetch", () => {
  const code = source("services/access.ts");

  assert.match(code, /authFetch\(`\$\{API_URL\}\/access\$\{path\}`/);
  assert.match(code, /"\/options"/);
  assert.match(code, /`\/users\?\$\{buildUsersQuery\(query\)\}`/);
  assert.match(code, /"\/users"[\s\S]*json\("POST"/);
  assert.match(code, /"\/organizations"[\s\S]*json\("POST"/);
  assert.match(code, /rol: input\.rol,\s+catalogo_ids: input\.catalogoIds,\s+confirm_last_admin: input\.confirmLastAdmin,/);
  assert.match(code, /\{ method: "DELETE" \}/);
  assert.match(code, /\/catalogs\/\$\{encodeURIComponent\(input\.catalogoId\)\}/);
  assert.doesNotMatch(code, /\bfetch\(/);                                        // nada sin token
});

test("revocar una organizacion o un catalogo pide confirmacion", () => {
  const code = source("components/access/EditAccessDialog.tsx");

  assert.equal((code.match(/<ConfirmDialog/g) ?? []).length, 3);                 // catalogo, organizacion y ultimo administrador
  assert.match(code, /title="Quitar catálogo"/);
  assert.match(code, /title="Revocar acceso a la organización"/);
  assert.match(code, /Es el último catálogo/);                                    // avisa que quedara sin acceso efectivo
});

test("el SUPER_ADMIN que deja una organizacion sin administradores recibe una confirmacion adicional y se reintenta con confirm_last_admin", () => {
  const code = source("components/access/EditAccessDialog.tsx");

  assert.match(code, /err\.code === "LAST_ADMIN" && err\.requiresConfirmation/);
  assert.match(code, /title="Dejar la organización sin administradores"/);
  assert.match(code, /run\(lastAdminRetry, true\)/);
  assert.match(code, /MSG_LAST_ADMIN/);
});

test("un ADMIN normal que choca con la proteccion del ultimo administrador solo ve el mensaje", () => {
  const code = source("components/access/EditAccessDialog.tsx");

  assert.match(code, /setError\(err instanceof AccessApiError \? err\.message/);
});

test("tras cada cambio se recarga la lista y se cierra el dialogo si el acceso ya no existe", () => {
  const detail = source("components/access/UserAccessDetail.tsx");
  const list = source("components/access/UserOrganizationAccessList.tsx");

  assert.match(detail, /onChanged=\{refresh\}/);                                 // la pagina vuelve a pedir al usuario al backend
  assert.match(list, /onChanged=\{onChanged\}/);
  assert.match(list, /editing && editingAssignment &&/);                         // si la asignacion desaparece (revocada) el dialogo de edicion se cierra
});

test("agregar un usuario no concede entrada: lo deja en la lista con 0 organizaciones para configurarlo", () => {
  const manager = source("components/access/AccessManager.tsx");
  const dialog = source("components/access/AddUserDialog.tsx");

  assert.doesNotMatch(manager, /GrantAccessDialog|setGrantFor/);                // el alta ya no abre «Conceder acceso»
  assert.match(manager, /setSearchInput\(user\.email\)/);                        // el usuario nuevo queda a la vista
  assert.match(manager, /Usa «Configurar» para asignarle organizaciones/);
  assert.match(dialog, /No tendrá acceso hasta que le concedas/);
  assert.match(manager, /dominio de ese correo no está permitido/);
});

test("revocar el ultimo catalogo conserva el vinculo y lo dice (sin acceso efectivo)", () => {
  const code = source("components/access/EditAccessDialog.tsx");

  assert.match(code, /conservará su rol/);
  assert.match(code, /MSG_NO_CATALOGS/);
});

// --- sin metadata tecnica ni segunda matriz ----------------------------------------------------------------------------------

test("la administracion de accesos no muestra ni pide proyecto, dataset ni rutas FTP", () => {
  for (const file of ACCESS_FILES) {
    assert.doesNotMatch(source(file), /proyecto_bigquery|dataset|ruta_ftp|FTP|bigquery|(?<!session)storage/i, file);
  }
});

test("el frontend no define permisos por rol: solo clasifica y muestra lo que decide el backend", () => {
  for (const file of ["components/access/AccessManager.tsx", "components/access/EditAccessDialog.tsx", "components/access/GrantAccessDialog.tsx"]) {
    assert.doesNotMatch(source(file), /appUser\??\.roles|is_super_admin|ROLE_PERMISSIONS/, file);
  }
});

test("la pagina existente de roles por organizacion sigue en su sitio", () => {
  assert.ok(readFileSync(new URL("../src/app/organizations/[organizationId]/roles/page.tsx", import.meta.url), "utf8").includes("Roles y usuarios"));
});
