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
  canViewCatalogAdminMetadata,
  canViewFieldConfiguration,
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
  assert.match(code, /\{showActions && <th scope="col" className=\{thStickyClass\}>Acciones<\/th>\}/);
  assert.match(code, /\{showActions && \(\s*<td className=\{tdClass\}>/);
  assert.match(code, /\{showEdit && !inactive && \(\s*<EditRecordLink\s+href=\{`\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalogId\}\/records\/\$\{registroId\}\/edit`\}/);
  assert.match(code, /\{showDelete && !retains && \(\s*<DeleteRecordButton/);
  assert.match(code, /\{showDelete && retains && <RecordStatusButton[^>]*mode=\"deactivate\"/);
  assert.match(code, /\{hasIdentity && inactive && canManage && \(/);                        // reactivar: solo administradores
  assert.match(code, /\{showEdit && hasEstadoFields && \(/);                            // la baja/alta tambien modifica el registro
  assert.match(code, /colSpan=\{fields\.length \+ \(showState \? 1 : 0\) \+ \(showActions \? 1 : 0\)\}/);
  assert.doesNotMatch(code, /role\s*[!=]==?\s*"(VIEWER|EDITOR|ADMIN)"/);                // sin comparaciones de rol sueltas
});

test("la tarjeta del catalogo: Eliminar solo se renderiza para ADMIN y SUPER_ADMIN (no basta con deshabilitarlo)", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.equal((page.match(/<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<RowActionsMenu label=\{`Acciones de \$\{catalog\.nombre\}`\}>\s*<DeactivateCatalogButton/g) ?? []).length, 2);   // tarjeta (movil) y tabla: siempre dentro de Can
  assert.doesNotMatch(source("components/DeactivateCatalogButton.tsx"), /disabled=\{[^}]*role/i);
});

test("el codigo de la organizacion y su bloque completo solo se dibujan para ADMIN y SUPER_ADMIN", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.match(page, /<Can organizationId=\{organizationId\} capability="VIEW_ADMIN_METADATA">\s*<InfoRow label="Código" value=\{organization\.codigo \?\? null\} \/>/);
  assert.equal((page.match(/label="Código"/g) ?? []).length, 1);
});

test("Nuevo catalogo y Catalogos inactivos son de ADMIN y SUPER_ADMIN", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.equal((page.match(/<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<Link href=\{newCatalogHref\}/g) ?? []).length, 1);   // PageHeader (visible en las dos pestañas)
  assert.match(page, /<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<Link\s+href=\{`\/organizations\/\$\{organizationId\}\/catalogs\/inactive`\}/);
});

test("pagina del catalogo: Importar y Nuevo registro solo para quien puede modificar registros; Crear tabla solo para administradores", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  // Importar vive en la navegacion contextual del catalogo, con la misma regla de visibilidad que el menu lateral.
  assert.match(page, /<CatalogSubNav organizationId=\{organizationId\} catalogId=\{catalogId\} current="records" \/>/);
  assert.match(source("components/CatalogSubNav.tsx"), /if \(canImportRecords\(role\)\) \{\s*items\.push\(\{ label: "Importar"/);
  assert.equal((page.match(/capability="WRITE_RECORDS">(\s*\{\/\*[^*]*\*\/\})?\s*<NewRecordButton /g) ?? []).length, 2);
  assert.match(page, /capability="MANAGE_CATALOG">\s*<CreateTableButton/);
});

test("pagina de campos: Nuevo campo, Crear tabla y la columna Acciones son de administradores", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.equal((page.match(/capability="MANAGE_FIELDS">\s*<Link href=\{newFieldHref\}/g) ?? []).length, 2);
  assert.match(page, /capability="MANAGE_CATALOG">\s*<CreateTableButton/);
  // La lista (CatalogFieldsTable) muestra el asa, las flechas y la columna Acciones solo con MANAGE_FIELDS.
  const table = source("components/CatalogFieldsTable.tsx");

  assert.match(table, /const canManage = can\(useRole\(organizationId\), "MANAGE_FIELDS"\);/);
  assert.match(table, /\{canManage && <th scope="col" className=\{`\$\{thClass\} !px-1 sm:!px-4`\}>Acciones<\/th>\}/);
  assert.match(table, /\{canManage && \(\s*<td className=\{`\$\{CELL\} pl-0 pr-1 sm:px-4`\}>[\s\S]*?DeleteCatalogFieldButton/);
});

test("catalogos inactivos: tabla fisica, solicitud de eliminacion y acciones son de administradores", () => {
  const page = source("app/organizations/[organizationId]/catalogs/inactive/page.tsx");

  assert.match(page, /capability="MANAGE_CATALOG">\s*<th scope="col" className=\{thClass\}>Tabla<\/th>/);
  assert.match(page, /capability="MANAGE_CATALOG">\s*<th scope="col" className=\{thClass\}>Solicitud de eliminación<\/th>\s*<th scope="col" className=\{thClass\}>Acciones<\/th>/);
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

// --- ronda de QA: Campos, estado de la organizacion y "Permite imagenes" ---------------------------------------------------------------

test("Campos es administracion: VIEWER y EDITOR no entran; ADMIN y SUPER_ADMIN si", () => {
  assert.equal(canViewFieldConfiguration(null), false);

  for (const account of [user("VIEWER"), user("EDITOR"), user("ADMIN", "orgB")]) {
    assert.equal(canViewFieldConfiguration(roleOf(account)), false);
  }

  for (const account of [user("ADMIN"), SUPER]) {
    assert.equal(canViewFieldConfiguration(roleOf(account)), true);
  }
});

test("EDITOR conserva crear, editar, eliminar e importar registros aunque no vea Campos", () => {
  const role = roleOf(user("EDITOR"));

  assert.equal(canCreateRecords(role), true);
  assert.equal(canEditRecords(role), true);
  assert.equal(canDeleteRecords(role), true);
  assert.equal(canImportRecords(role), true);
  assert.equal(canViewFieldConfiguration(role), false);
});

test("el estado de la organizacion, 'Permite imagenes' y el codigo son metadata administrativa: VIEWER y EDITOR no, ADMIN y SUPER_ADMIN si", () => {
  for (const [account, expected] of [[user("VIEWER"), false], [user("EDITOR"), false], [user("ADMIN"), true], [SUPER, true]]) {
    const role = roleOf(account);

    assert.equal(canViewOrganizationAdminMetadata(role), expected, role);
    assert.equal(canViewCatalogAdminMetadata(role), expected, role);
  }
});

test("pagina de la organizacion: el badge Activa y 'Permite imagenes' se renderizan solo con VIEW_ADMIN_METADATA (sin hueco)", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.match(page, /<Can organizationId=\{organizationId\} capability="VIEW_ADMIN_METADATA">\s*<Badge tone=\{organization\.activo \? "success" : "neutral"\}>/);
  assert.match(page, /<Can organizationId=\{organizationId\} capability="VIEW_ADMIN_METADATA">\s*<td className=\{tdClass\}>\s*<Badge tone=\{catalog\.permite_imagenes/);
  assert.equal((page.match(/capability="VIEW_ADMIN_METADATA"/g) ?? []).length, 8);                // Activa (encabezado), Configurar, columna y celda Imagenes, insignia de la tarjeta movil, Codigo, Estado e Informacion administrativa
  assert.doesNotMatch(page, /\{organization\.activo \? "Activa"[\s\S]{0,40}$/);                        // no queda ningun "Activa" fuera de Can
});

test("la foto de un registro sigue siendo contenido: el render de IMAGEN no depende de permite_imagenes", () => {
  const table = source("components/RecordsTable.tsx");

  assert.match(table, /fieldType === "IMAGEN"/);
  assert.doesNotMatch(table, /permite_imagenes/);
});

test("el catalogo oculta el enlace Campos a VIEWER y el menu lateral tambien", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(source("components/CatalogSubNav.tsx"), /if \(canViewFieldConfiguration\(role\)\) \{\s*items\.push\(\{ label: "Campos"/);
  assert.match(sidebar, /canViewFieldConfiguration\(effectiveRole\(appUser, orgId\)\)/);
  assert.equal((page.match(/\/fields`/g) ?? []).length, 0);                                          // la pagina ya no enlaza a Campos: solo la navegacion contextual (con guarda)
});

test("la pantalla Campos para VIEWER muestra acceso restringido (el backend responde 403) en lugar de la configuracion", () => {
  const page = source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx");

  assert.match(page, /\/Error API: 403\/\.test\(error\.message\)/);
  assert.match(page, /No tienes acceso a esta sección\./);
  assert.match(page, /Volver al catálogo/);
  assert.ok(page.indexOf("Error API: 403") < page.indexOf("Nuevo campo"));                            // la guarda va antes de dibujar la configuracion
});

test("la rejilla de organizaciones solo dibuja el codigo si el backend lo envio", () => {
  const grid = source("components/OrganizationsGrid.tsx");

  assert.match(grid, /organizations\.some\(\(organization\) => organization\.codigo !== undefined\)/);
  assert.match(grid, /\(value \?\? ""\)\.toLowerCase\(\)\.includes\(term\)/);
});

test("VIEWER conserva solo lectura: ver, buscar, filtrar, paginar y exportar siguen sin guarda de rol", () => {
  const table = source("components/RecordsTable.tsx");
  const catalog = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(table, /<FilterBar/);
  assert.match(table, /search=\{\{ value: search/);
  assert.match(table, /<ColumnHeaderFilter/);
  assert.match(table, /<TableFooter/);                                               // pie con la paginacion (sin guarda de rol)
  assert.match(catalog, /<ExportButton/);
  assert.doesNotMatch(catalog.match(/<ExportButton[\s\S]*?\/>/)[0], /Can/);
});