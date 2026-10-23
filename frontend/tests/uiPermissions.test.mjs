// Permisos de la interfaz por rol efectivo (`npm test`). Ocultar un control NO es autorizacion: el backend sigue siendo la autoridad (hay pruebas de backend para eso).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  ROLE_CAPABILITIES,
  can,
  canCreateRecords,
  canDeleteRecords,
  canEditRecords,
  canImportRecords,
  canManageCatalog,
  canManageFields,
  canViewOrganizationAdminMetadata,
  effectiveRole,
  hasRecordActions,
} from "../src/lib/uiPermissions.ts";

// Sin importar los saltos de linea del checkout (LF o CRLF segun core.autocrlf).
const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));
const backend = read(new URL("../../backend/app/utils/authorization.py", import.meta.url));

const ORG = "orgA";
const user = (rol, org = ORG) => ({ is_super_admin: false, roles: [{ organizacion_id: org, rol }] });
const SUPER = { is_super_admin: true, roles: [] };

const roleOf = (account, org = ORG) => effectiveRole(account, org);

// --- rol efectivo -------------------------------------------------------------------------------------------------------------------------

test("el rol efectivo sale de la sesion del backend, por organizacion", () => {
  assert.equal(roleOf(user("VIEWER")), "VIEWER");
  assert.equal(roleOf(user("editor")), "EDITOR");
  assert.equal(roleOf(user("ADMIN")), "ADMIN");
  assert.equal(roleOf(SUPER), "SUPER_ADMIN");
  assert.equal(roleOf(SUPER, "cualquiera"), "SUPER_ADMIN");
});

test("sin sesion, sin rol en esa organizacion o con un rol desconocido: sin rol (no se muestra nada)", () => {
  assert.equal(roleOf(null), null);
  assert.equal(roleOf(undefined), null);
  assert.equal(roleOf(user("VIEWER", "orgB")), null);
  assert.equal(roleOf(user("ROOT")), null);
  assert.equal(roleOf({ is_super_admin: false, roles: [] }), null);
  assert.equal(effectiveRole(user("ADMIN"), null), null);
});

test("con varios roles en la misma organizacion gana el de mas permisos (como el backend)", () => {
  const account = { is_super_admin: false, roles: [{ organizacion_id: ORG, rol: "VIEWER" }, { organizacion_id: ORG, rol: "ADMIN" }, { organizacion_id: "orgB", rol: "VIEWER" }] };

  assert.equal(roleOf(account), "ADMIN");
  assert.equal(roleOf(account, "orgB"), "VIEWER");
});

test("el rol no se infiere del correo, del dominio ni de la ruta", () => {
  const account = { is_super_admin: false, email: "admin@grupogranauto.mx", roles: [{ organizacion_id: ORG, rol: "VIEWER" }] };

  assert.equal(roleOf(account), "VIEWER");
  assert.doesNotMatch(source("lib/uiPermissions.ts").replace(/\/\/.*$/gm, ""), /\bemail\b|\bdominio\b|\bpathname\b|window\.location/);
});

// --- VIEWER = solo lectura ---------------------------------------------------------------------------------------------------------------

test("VIEWER: no puede editar, borrar, crear ni importar registros ni administrar campos o catalogos", () => {
  const role = roleOf(user("VIEWER"));

  assert.equal(canEditRecords(role), false);
  assert.equal(canDeleteRecords(role), false);
  assert.equal(canCreateRecords(role), false);
  assert.equal(canImportRecords(role), false);
  assert.equal(canManageFields(role), false);
  assert.equal(canManageCatalog(role), false);
  assert.equal(canViewOrganizationAdminMetadata(role), false);
  assert.equal(can(role, "READ"), true);
  assert.equal(can(role, "EXPORT"), true);
});

test("VIEWER: la columna ACCIONES no se dibuja (no hay ninguna accion disponible)", () => {
  assert.equal(hasRecordActions(roleOf(user("VIEWER"))), false);
  assert.equal(hasRecordActions(null), false);
});

// --- EDITOR ---------------------------------------------------------------------------------------------------------------------------------

test("EDITOR: conserva la edicion de registros autorizada y no gana nada administrativo", () => {
  const role = roleOf(user("EDITOR"));

  assert.equal(canEditRecords(role), true);
  assert.equal(canDeleteRecords(role), true);                 // en el backend borrar un registro es WRITE_RECORDS (EDITOR)
  assert.equal(canCreateRecords(role), true);
  assert.equal(canImportRecords(role), true);
  assert.equal(hasRecordActions(role), true);

  assert.equal(canManageCatalog(role), false);                // sin Eliminar catalogo
  assert.equal(canManageFields(role), false);
  assert.equal(canViewOrganizationAdminMetadata(role), false); // sin Codigo de la organizacion
});

// --- ADMIN y SUPER_ADMIN ----------------------------------------------------------------------------------------------------------------

test("ADMIN y SUPER_ADMIN: codigo de la organizacion, gestion de catalogos y de campos, y acciones sobre registros", () => {
  for (const account of [user("ADMIN"), SUPER]) {
    const role = roleOf(account);

    assert.equal(canViewOrganizationAdminMetadata(role), true, role);
    assert.equal(canManageCatalog(role), true, role);
    assert.equal(canManageFields(role), true, role);
    assert.equal(canEditRecords(role), true, role);
    assert.equal(canDeleteRecords(role), true, role);
    assert.equal(canImportRecords(role), true, role);
    assert.equal(hasRecordActions(role), true, role);
  }
});

test("ADMIN de otra organizacion no es ADMIN aqui", () => {
  const role = roleOf(user("ADMIN", "orgB"));

  assert.equal(canManageCatalog(role), false);
  assert.equal(canViewOrganizationAdminMetadata(role), false);
});

// --- la tabla refleja la del backend (no la amplia) -----------------------------------------------------------------------

function backendSets() {
  const names = (text) => [...text.matchAll(/Permission\.([A-Z_]+)/g)].map((m) => m[1]);
  const viewer = names(backend.match(/_VIEWER = frozenset\(\{([^}]*)\}\)/)[1]);
  const editor = [...viewer, ...names(backend.match(/_EDITOR = _VIEWER \| \{([^}]*)\}/)[1])];
  const admin = [...editor, ...names(backend.match(/_ADMIN = _EDITOR \| \{([^}]*)\}/)[1])];

  return { VIEWER: viewer.sort(), EDITOR: editor.sort(), ADMIN: admin.sort() };
}

test("la matriz de la interfaz es exactamente la del backend (ROLE_PERMISSIONS)", () => {
  const expected = backendSets();

  for (const role of ["VIEWER", "EDITOR", "ADMIN"]) {
    assert.deepEqual([...ROLE_CAPABILITIES[role]].sort(), expected[role], role);
  }
});

test("las capacidades de la interfaz son las permisos del backend", () => {
  const enumNames = [...backend.match(/class Permission\(str, Enum\):([\s\S]*?)\n\n/)[1].matchAll(/^\s+([A-Z_]+) = "/gm)].map((m) => m[1]).sort();

  assert.deepEqual([...ROLE_CAPABILITIES.ADMIN].sort(), enumNames);
});

// --- pantallas ------------------------------------------------------------------------------------------------------------------------------

test("la tabla de registros usa los helpers: sin Editar/Eliminar ni columna ACCIONES para quien no puede modificar", () => {
  const code = source("components/RecordsTable.tsx");

  assert.match(code, /const showEdit = canEditRecords\(role\)/);
  assert.match(code, /const showDelete = canDeleteRecords\(role\)/);
  assert.match(code, /const showActions = hasRecordActions\(role\)/);
  assert.match(code, /\{showActions && <th className=\{thStickyClass\}>Acciones<\/th>\}/);
  assert.match(code, /\{showActions && \(\s*<td className=\{tdClass\}>/);
  assert.match(code, /\{showEdit && \(\s*<Link\s+href=\{`\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalogId\}\/records\/\$\{registroId\}\/edit`\}/);
  assert.match(code, /\{showDelete && \(\s*<DeleteRecordButton/);
  assert.match(code, /\{showEdit && hasEstadoFields && \(/);                            // la baja/alta tambien modifica el registro
  assert.match(code, /colSpan=\{fields\.length \+ \(showActions \? 1 : 0\)\}/);
  assert.doesNotMatch(code, /role\s*[!=]==?\s*"(VIEWER|EDITOR|ADMIN)"/);                // sin comparaciones de rol sueltas
});

test("la tarjeta del catalogo: Eliminar solo se renderiza para ADMIN y SUPER_ADMIN (no basta con deshabilitarlo)", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.match(page, /<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<div className="border-t border-line px-5 py-3">\s*<DeactivateCatalogButton/);
  assert.doesNotMatch(source("components/DeactivateCatalogButton.tsx"), /disabled=\{[^}]*role/i);
});

test("el codigo de la organizacion y su bloque completo solo se dibujan para ADMIN y SUPER_ADMIN", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.match(page, /<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<dl className=[^>]*>\s*<MetaItem label="Código" value=\{organization\.codigo\} \/>/);
  assert.equal((page.match(/label="Código"/g) ?? []).length, 1);
});

test("Nuevo catalogo y Catalogos inactivos son de ADMIN y SUPER_ADMIN", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.equal((page.match(/<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<Link\s+href=\{`\/organizations\/\$\{organizationId\}\/catalogs\/new`\}/g) ?? []).length, 2);
  assert.match(page, /<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<Link\s+href=\{`\/organizations\/\$\{organizationId\}\/catalogs\/inactive`\}/);
});

test("pagina del catalogo: Importar y Nuevo registro solo para quien puede modificar registros; Crear tabla solo para administradores", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(page, /capability="IMPORT_RECORDS">\s*<Link\s+href=\{`[^`]*\/import`\}/);
  assert.equal((page.match(/capability="WRITE_RECORDS">\s*<Link\s+href=\{`[^`]*\/new`\}/g) ?? []).length, 2);
  assert.match(page, /capability="MANAGE_CATALOG">\s*<CreateTableButton/);
});

test("pagina de campos: Nuevo campo, Crear tabla y la columna Acciones son de administradores", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.equal((page.match(/capability="MANAGE_FIELDS">\s*<Link href=\{newFieldHref\}/g) ?? []).length, 2);
  assert.match(page, /capability="MANAGE_CATALOG">\s*<CreateTableButton/);
  assert.match(page, /capability="MANAGE_FIELDS">\s*<th className=\{thClass\}>Acciones<\/th>/);
  assert.match(page, /capability="MANAGE_FIELDS">\s*<td className=\{tdClass\}>[\s\S]*?DeleteCatalogFieldButton[\s\S]*?<\/Can>/);
});

test("catalogos inactivos: tabla fisica, solicitud de eliminacion y acciones son de administradores", () => {
  const page = source("app/organizations/[organizationId]/catalogs/inactive/page.tsx");

  assert.match(page, /capability="MANAGE_CATALOG">\s*<th className=\{thClass\}>Tabla<\/th>/);
  assert.match(page, /capability="MANAGE_CATALOG">\s*<th className=\{thClass\}>Solicitud de eliminación<\/th>\s*<th className=\{thClass\}>Acciones<\/th>/);
  assert.match(page, /capability="MANAGE_CATALOG">\s*<td className=\{tdClass\}>\s*\{catalog\.borrado_solicitado/);
});

test("el menu lateral no ofrece Importar ni Catalogos inactivos a quien no puede usarlos", () => {
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /if \(canManageCatalog\(role\)\) \{\s*items\.push\(\{\s*label: "Catálogos inactivos"/);
  assert.match(sidebar, /canImportRecords\(effectiveRole\(appUser, orgId\)\)/);
});

test("el componente Can no renderiza nada (ni deshabilitado ni vacio) sin la capacidad", () => {
  const code = source("components/Can.tsx");

  assert.match(code, /return can\(role, capability\) \? <>\{children\}<\/> : null;/);
});

test("no hay comparaciones de rol dispersas en las pantallas migradas", () => {
  for (const path of [
    "components/RecordsTable.tsx",
    "components/shell/Sidebar.tsx",
    "app/organizations/[organizationId]/page.tsx",
    "app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx",
    "app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx",
    "app/organizations/[organizationId]/catalogs/inactive/page.tsx",
  ]) {
    assert.doesNotMatch(source(path), /\brol\s*[!=]==?\s*"|role\s*[!=]==?\s*"(VIEWER|EDITOR|ADMIN)"/, path);
  }
});
