// /accesos como LISTADO DE USUARIOS y /accesos/[userId] como pagina de configuracion de cada usuario (`npm test`).
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

import {
  ACCESS_LIST_STATE_KEY,
  DETAIL_PAGE_SIZE,
  EMPTY_LIST_STATE,
  MAX_DETAIL_PAGES,
  organizationCount,
  organizationCountLabel,
  parseListState,
  userDetailHref,
  userHeadline,
  usersRangeLabel,
} from "../src/lib/accessAdmin.ts";
import { isTopDialog, popDialog, pushDialog } from "../src/lib/dialogStack.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8").replace(/\r\n/g, "\n");

const assignment = (organizacion_id, rol = "ADMIN", catalogs = []) => ({
  usuario_organizacion_id: `uo-${organizacion_id}`,
  organizacion_id,
  organizacion_nombre: organizacion_id.toUpperCase(),
  rol,
  all_catalogs: rol === "ADMIN",
  catalogs,
  catalog_count: catalogs.length,
  effective: rol === "ADMIN" || catalogs.length > 0,
});

// --- conteo -------------------------------------------------------------------------------------------------------------------------------

test("organizationCount: 0 sin organizaciones, 1, y muchas; la misma organizacion no se cuenta dos veces", () => {
  assert.equal(organizationCount({ assignments: [] }), 0);
  assert.equal(organizationCount({ assignments: [assignment("a")] }), 1);

  const eleven = Array.from({ length: 11 }, (_, i) => assignment(`org${i}`));

  assert.equal(organizationCount({ assignments: eleven }), 11);
  assert.equal(organizationCount({ assignments: Array.from({ length: 25 }, (_, i) => assignment(`org${i}`)) }), 25);
  assert.equal(organizationCount({ assignments: [assignment("a"), { ...assignment("a", "EDITOR"), usuario_organizacion_id: "otro" }] }), 1);
});

test("el conteo usa solo lo que el backend devuelve: vinculos activos hacia organizaciones activas (los revocados nunca llegan)", () => {
  const lib = source("lib/accessAdmin.ts");

  assert.match(source("components/access/AccessManager.tsx"), /organizationCount\(user\)/);
  assert.doesNotMatch(lib.slice(lib.indexOf("export function organizationCount("), lib.indexOf("export function organizationCountLabel")), /activo|revocad|fetch/);   // sin reglas propias: cuenta lo recibido
});

test("etiqueta: «0 organizaciones», «1 organización», «n organizaciones»", () => {
  assert.equal(organizationCountLabel(0), "0 organizaciones");
  assert.equal(organizationCountLabel(1), "1 organización");
  assert.equal(organizationCountLabel(2), "2 organizaciones");
  assert.equal(organizationCountLabel(11), "11 organizaciones");
});

// --- paginacion por usuario ---------------------------------------------------------------------------------------------------------------

test("la paginacion cuenta USUARIOS: «1–25 de 87 usuarios»", () => {
  assert.equal(usersRangeLabel({ page: 1, pageSize: 25, total: 87, shown: 25 }), "1–25 de 87 usuarios");
  assert.equal(usersRangeLabel({ page: 2, pageSize: 25, total: 87, shown: 25 }), "26–50 de 87 usuarios");
  assert.equal(usersRangeLabel({ page: 4, pageSize: 25, total: 87, shown: 12 }), "76–87 de 87 usuarios");
  assert.equal(usersRangeLabel({ page: 1, pageSize: 25, total: 1, shown: 1 }), "1 usuario");
  assert.equal(usersRangeLabel({ page: 1, pageSize: 25, total: 0, shown: 0 }), "0 usuarios");
  assert.doesNotMatch(usersRangeLabel({ page: 1, pageSize: 25, total: 152, shown: 25 }), /asignaci/i);
});

test("el total y la pagina vienen del servidor por usuario: la pantalla no vuelve a agrupar ni a paginar filas", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.match(manager, /usersRangeLabel\(\{ page: loaded\.data\.page, pageSize: loaded\.data\.page_size, total: loaded\.data\.total, shown: users\.length \}\)/);
  assert.match(manager, /<TableFooter\s+page=\{loaded\.data\.page\}\s+pageSize=\{loaded\.data\.page_size\}\s+total=\{loaded\.data\.total\}/);
  assert.doesNotMatch(manager, /\.flatMap\(|\.slice\(|reduce\(/);                                          // ninguna reagrupacion en el cliente
});

// --- tabla principal ----------------------------------------------------------------------------------------------------------------------

test("una sola fila por usuario con tres columnas: Usuario, Organizaciones y Acción", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.equal((manager.match(/<tr key=\{user\.usuario_id\}/g) ?? []).length, 1);                           // una fila por usuario
  assert.equal((manager.match(/<th /g) ?? []).length, 3);
  for (const heading of ["Usuario", "Organizaciones", "Acción"]) {
    assert.match(manager, new RegExp(`<th scope="col" className=\\{thClass\\}>${heading}</th>`));
  }

  assert.doesNotMatch(manager, /<th scope="col" className=\{thClass\}>(Organización|Rol|Catálogos)<\/th>/);            // ni organizacion individual, ni rol, ni catalogos
  assert.doesNotMatch(manager, /assignment|\.assignments|catalogSummary|ROLE_TONES/);                       // el detalle esta en la pagina del usuario
});

test("«Configurar» es un enlace de navegacion a la pagina del usuario (no abre ningun modal) y no hay Editar ni Conceder acceso en la tabla", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.match(manager, /import Link from "next\/link";/);
  assert.match(manager, /<Link href=\{userDetailHref\(user\.usuario_id\)\} aria-label=\{`Configurar a \$\{user\.nombre \|\| user\.email\}`\}/);
  assert.equal((manager.match(/<ConfigureLink user=\{user\}/g) ?? []).length, 2);                           // tabla (tablet/escritorio) y tarjeta (movil): el mismo enlace
  assert.doesNotMatch(manager, /router\.|window\.location|location\.href/);                                  // navegacion SPA: sin recarga completa
  assert.doesNotMatch(manager, /Modal|UserAccessDialog|GrantAccessDialog|EditAccessDialog|setConfiguring/);   // la configuracion ya no es una ventana emergente
  assert.doesNotMatch(manager, />\s*Editar\s*</);
  assert.doesNotMatch(manager, /Conceder acceso/);
});

test("el usuario conserva avatar, nombre cuando existe, correo y Pendiente; el correo no se repite", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.match(manager, /\{initials\(user\)\}/);
  assert.match(manager, /\{name \?\? email\}/);
  assert.match(manager, /\{name && <p className="truncate text-xs text-muted">\{email\}<\/p>\}/);
  assert.match(manager, /user\.pendiente && <Badge tone="neutral">Pendiente<\/Badge>/);

  assert.deepEqual(userHeadline({ nombre: "Ana Pérez", email: "ana@example.com" }), { name: "Ana Pérez", email: "ana@example.com" });
  assert.deepEqual(userHeadline({ nombre: "pendiente@example.com", email: "pendiente@example.com" }), { name: null, email: "pendiente@example.com" });
  assert.deepEqual(userHeadline({ nombre: "", email: "x@y.mx" }), { name: null, email: "x@y.mx" });
});

test("la barra solo tiene busqueda, estado del usuario y Agregar usuario; los filtros de organizacion y rol no vuelven", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.match(manager, /getAccessUsers\(\{ search, estado, page \}, controller\.signal\)/);
  assert.doesNotMatch(manager, /organizationId|setRol|Filtrar por (organización|rol)|Todas las organizaciones|Todos los roles/);
  assert.match(manager, /aria-label="Filtrar por estado"/);
  assert.match(manager, /label: "Buscar por nombre o correo"/);                                           // nombre accesible del buscador (FilterBar)
  assert.match(manager, /ADD_USER_REQUEST_EVENT/);                                                          // «Agregar usuario» abre el dialogo desde el PageHeader
  assert.match(source("components/access/AddUserAction.tsx"), /Agregar usuario/);
});

test("diseno: tokens del tema (claro y oscuro), sin colores fijos; tabla en tablet/escritorio y tarjetas en movil sin scroll horizontal", () => {
  const files = ["components/access/AccessManager.tsx", "components/access/UserAccessDetail.tsx", "components/access/UserOrganizationAccessList.tsx", "app/accesos/[userId]/page.tsx"];

  for (const file of files) {
    assert.doesNotMatch(source(file), /bg-white|text-black|bg-gray-|text-gray-|#[0-9a-fA-F]{3,6}\b|\bdark:/, file);   // todo por tokens: el tema oscuro sale de los tokens
  }

  const manager = source("components/access/AccessManager.tsx");

  assert.match(manager, /<div className="hidden overflow-x-auto md:block">/);                               // desde 768 px: tabla de 3 columnas
  assert.match(manager, /<ul className="divide-y divide-line md:hidden">/);                                 // movil (< 768 px): tarjetas
  assert.match(manager, /w-full`\}>\s*<UserIdentity/);                                                       // la columna de usuario absorbe el ancho: no crece con las organizaciones
});

// --- recordar busqueda, estado y pagina ---------------------------------------------------------------------------------------------------

test("parseListState: devuelve lo guardado si es valido y vuelve al estado por defecto con cualquier otra cosa", () => {
  assert.deepEqual(parseListState(JSON.stringify({ search: "ana", estado: "activo", page: 3 })), { search: "ana", estado: "activo", page: 3 });
  assert.deepEqual(parseListState(null), EMPTY_LIST_STATE);
  assert.deepEqual(parseListState(""), EMPTY_LIST_STATE);
  assert.deepEqual(parseListState("no es json"), EMPTY_LIST_STATE);
  assert.deepEqual(parseListState(JSON.stringify({ search: 5, estado: "cualquiera", page: -2 })), { search: "", estado: "", page: 1 });
  assert.deepEqual(parseListState(JSON.stringify({ page: 2.5 })), EMPTY_LIST_STATE);
  assert.equal(parseListState(JSON.stringify({ search: "x".repeat(500) })).search.length, 100);
  assert.deepEqual(parseListState(JSON.stringify(null)), EMPTY_LIST_STATE);
});

test("la lista recuerda busqueda, estado y pagina (sessionStorage, protegido con try/catch) y las recupera antes de la primera consulta", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.equal(ACCESS_LIST_STATE_KEY, "catalog-manager-access-list");
  assert.match(manager, /window\.sessionStorage\.getItem\(ACCESS_LIST_STATE_KEY\)/);
  assert.match(manager, /window\.sessionStorage\.setItem\(ACCESS_LIST_STATE_KEY, JSON\.stringify\(\{ search, estado, page \}\)\)/);
  assert.equal((manager.match(/try \{/g) ?? []).length >= 2, true);
  assert.match(manager, /useSyncExternalStore\(subscribeNothing, \(\) => true, \(\) => false\)/);            // solo se dibuja en el navegador: sin diferencias con el HTML del servidor
  assert.match(manager, /const \[initial\] = useState\(\(\) => readSavedState\(initialEstado\)\)/);                 // `?estado=` de un indicador del resumen (ya validado por la pagina) gana sobre lo recordado
  assert.match(manager, /if \(next !== committedSearch\.current\) \{/);                                      // la pagina recordada no se reinicia al montar
});

// --- ruta y pagina del usuario ------------------------------------------------------------------------------------------------------------

test("la URL usa el identificador estable del usuario (usuario_id codificado), nunca el correo", () => {
  assert.equal(userDetailHref("8f1c2a40-aaaa-bbbb-cccc-0123456789ab"), "/accesos/8f1c2a40-aaaa-bbbb-cccc-0123456789ab");
  assert.equal(userDetailHref("a/b?c"), "/accesos/a%2Fb%3Fc");
  assert.doesNotMatch(userDetailHref("u1"), /@/);

  const manager = source("components/access/AccessManager.tsx");

  assert.match(manager, /userDetailHref\(user\.usuario_id\)/);
  assert.doesNotMatch(manager, /userDetailHref\(user\.email\)|encodeURIComponent\(user\.email\)/);
});

test("existe la ruta /accesos/[userId] con titulo y descripcion; el retorno a Accesos lo da la miga del PageHeader (sin enlace duplicado)", () => {
  assert.ok(existsSync(new URL("../src/app/accesos/[userId]/page.tsx", import.meta.url)));

  const page = source("app/accesos/[userId]/page.tsx");

  assert.match(page, /params: Promise<\{ userId: string \}>/);
  assert.match(page, /const \{ userId \} = await params;/);
  assert.doesNotMatch(page, /Volver a Accesos|<Link |ArrowLeft/);
  assert.match(page, /title="Configurar usuario"/);
  assert.match(page, /Administra las organizaciones, roles y catálogos asignados a este usuario\./);
  assert.match(page, /<UserAccessDetail userId=\{userId\} \/>/);
  assert.match(source("app/accesos/page.tsx"), /Administra los usuarios que pueden entrar a Catalog Manager y configura sus organizaciones, roles y catálogos\./);
});

test("el usuario se carga por su id al abrir la pagina (refresco o URL directa), sin depender de la lista: recorre /access/users hasta encontrarlo", () => {
  const detail = source("components/access/UserAccessDetail.tsx");
  const service = source("services/access.ts");

  assert.match(detail, /getAccessUser\(userId, controller\.signal\)/);
  assert.match(detail, /\[allowed, denied, userId, tick\]/);
  assert.doesNotMatch(detail, /sessionStorage|localStorage|useSearchParams/);                              // nada guardado antes alimenta la pagina
  assert.match(service, /for \(let page = 1; page <= MAX_DETAIL_PAGES; page \+= 1\)/);
  assert.match(service, /getAccessUsers\(\{ page, pageSize: DETAIL_PAGE_SIZE \}, signal\)/);
  assert.match(service, /result\.data\.find\(\(user\) => user\.usuario_id === userId\)/);
  assert.match(service, /if \(page >= result\.total_pages\) \{\s*return null;/);
  assert.equal(DETAIL_PAGE_SIZE, 100);
  assert.equal(MAX_DETAIL_PAGES * DETAIL_PAGE_SIZE, 1000);                                                  // igual que lo que el backend recorre como maximo
  assert.doesNotMatch(service.slice(service.indexOf("async function getAccessUser("), service.indexOf("export interface JobTitles")), /\/users\/\$\{|\/access\/users\/\$/);  // sin endpoint nuevo por id
});

test("usuario inexistente o fuera del alcance del ADMIN: «Usuario no encontrado»; 403: acceso denegado; otro error: reintentar", () => {
  const detail = source("components/access/UserAccessDetail.tsx");

  assert.match(detail, /if \(loaded\.error \|\| loaded\.user === null\) \{/);
  assert.match(detail, /<BreadcrumbLabel labelKey=\{`user:\$\{userId\}`\} label="" \/>/);                  // el nombre visto antes no queda en las migas de pan
  assert.match(detail, /title="Usuario no encontrado"/);
  assert.match(detail, /El usuario no existe o no tienes permiso para administrarlo\./);
  assert.match(detail, /href="\/accesos"[^>]*>Volver a Accesos/);
  assert.match(detail, /err\.status === 403/);
  assert.match(detail, /Reintentar/);
});

test("encabezado del usuario: avatar, nombre, correo, estado, Pendiente y numero de organizaciones", () => {
  const detail = source("components/access/UserAccessDetail.tsx");

  assert.match(detail, /\{initials\(user\)\}/);
  assert.match(detail, /headline\.name \?\? headline\.email/);
  assert.match(detail, /headline\.name && <p className="truncate text-sm text-muted">\{headline\.email\}<\/p>/);
  assert.match(detail, /user\.activo \? "Activo" : "Inactivo"/);
  assert.match(detail, /user\.pendiente && <Badge tone="neutral">Pendiente<\/Badge>/);
  assert.match(detail, /organizationCountLabel\(organizationCount\(user\)\)/);
  assert.match(detail, /<BreadcrumbLabel labelKey=\{`user:\$\{user\.usuario_id\}`\}/);
});

test("migas de pan: /accesos es de primer nivel (sin migas) y Accesos / nombre del usuario en el detalle; el menu lateral sigue activo en la pagina del usuario", () => {
  const crumbs = source("lib/breadcrumbs.ts");

  assert.doesNotMatch(crumbs, /pathname === "\/accesos"/);
  assert.match(crumbs, /pathname\.startsWith\("\/accesos\/"\)/);
  assert.match(crumbs, /\{ label: "Accesos", href: "\/accesos" \}/);
  assert.match(crumbs, /labels\[`user:\$\{userId\}`\] \|\| "Configurar usuario"/);
  assert.match(source("components/shell/Sidebar.tsx"), /pathname\.startsWith\("\/accesos\/"\)/);
});

// --- organizaciones del usuario -----------------------------------------------------------------------------------------------------------

test("la seccion Organizaciones crece con la pagina: una tarjeta por organizacion, sin modal ni scroll interno", () => {
  const list = source("components/access/UserOrganizationAccessList.tsx");

  assert.match(list, /user\.assignments\.map\(\(assignment\) => \(\s*<li\s+key=\{assignment\.usuario_organizacion_id\}/);   // cada organizacion UNA vez
  assert.doesNotMatch(list, /max-h-|overflow-y-auto|overflow-auto|<Modal/);                                // scroll normal de la pagina; el contenedor no es un modal
  assert.match(list, /flex flex-col gap-3 rounded-lg border border-line bg-surface p-4 md:grid/);          // movil: tarjeta vertical; ancho: filas en rejilla
  assert.match(list, /flex flex-col gap-2 sm:flex-row md:justify-end/);                                      // movil: Editar y Revocar apilados
  assert.match(list, /assignment\.organizacion_nombre/);
  assert.match(list, /Rol:/);
  assert.match(list, /Catálogos:/);
});

test("ADMIN muestra «Todos» y VIEWER/EDITOR sus catalogos asignados; sin catalogos se avisa que no hay acceso efectivo", () => {
  const list = source("components/access/UserOrganizationAccessList.tsx");
  const catalogs = list.slice(list.indexOf("function CatalogsLine"), list.indexOf("// Seccion «Organizaciones»"));

  assert.match(catalogs, /if \(assignment\.all_catalogs\) \{\s*return <span className="text-ink">Todos<\/span>;/);
  assert.match(catalogs, /if \(!assignment\.effective\) \{\s*return <Badge tone="warning">\{MSG_NO_CATALOGS\}<\/Badge>;/);
  assert.match(catalogs, /assignment\.catalogs\.map\(\(catalog\) =>/);
  assert.doesNotMatch(list, /catalogoIds|catalogo_ids/);                                                     // no se crean ni inventan asignaciones desde aqui
});

test("agregar organizacion reutiliza el flujo multi-organizacion (GrantAccessDialog) y excluye las que ya tiene", () => {
  const list = source("components/access/UserOrganizationAccessList.tsx");

  assert.match(list, /import GrantAccessDialog from "@\/components\/access\/GrantAccessDialog";/);
  assert.match(list, /Agregar organización/);
  assert.match(list, /excludeOrganizationIds=\{assignedIds\}/);
  assert.match(list, /onPartial=\{onChanged\}/);                                                              // exito parcial: la pagina ya se recarga
  assert.doesNotMatch(list, /grantMultiple|runGrants|planGrants|MultiSelect|CatalogPicker/);                  // la logica sigue en un solo lugar (Grant/Edit)
  assert.match(source("components/access/GrantAccessDialog.tsx"), /MultiSelect/);
  assert.match(source("components/access/GrantAccessDialog.tsx"), /inFlight\.current/);                       // proteccion contra doble envio intacta
});

test("editar rol/catalogos y revocar reutilizan EditAccessDialog; LAST_ADMIN y las reglas de rol siguen donde estaban", () => {
  const list = source("components/access/UserOrganizationAccessList.tsx");
  const edit = source("components/access/EditAccessDialog.tsx");

  assert.match(list, /import EditAccessDialog from "@\/components\/access\/EditAccessDialog";/);
  assert.match(list, /mode: "edit" \}\)/);
  assert.match(list, /mode: "revoke" \}\)/);
  assert.match(list, /mode=\{editing\.mode\}/);
  assert.match(edit, /roleChangeNeedsCatalogs\(assignment\.rol, newRole\)/);                                   // ADMIN -> EDITOR pide catalogos
  assert.match(edit, /err\.code === "LAST_ADMIN" && err\.requiresConfirmation/);
  assert.match(edit, /title="Dejar la organización sin administradores"/);
  assert.match(edit, /<CatalogPicker/);
  assert.equal((edit.match(/<ConfirmDialog/g) ?? []).length, 3);
});

test("«Revocar» abre directamente la confirmacion; cancelar o terminar cierra, y un error muestra el dialogo completo", () => {
  const edit = source("components/access/EditAccessDialog.tsx");

  assert.match(edit, /mode\?: "edit" \| "revoke";/);
  assert.match(edit, /useState\(mode === "revoke"\)/);
  assert.match(edit, /mode === "revoke" \? \{ kind: "revokeOrganization" \} : null/);
  assert.match(edit, /<Modal\s+open=\{!revokeOnly\}/);                                                         // en modo revocar solo se ve la confirmacion
  assert.match(edit, /setRevokeOnly\(false\);\s*\/\/ el error se muestra en el dialogo completo/);
  assert.match(edit, /if \(revokeOnly\) \{\s*onClose\(\);/);
});

test("la pagina del usuario no define permisos: el backend decide (ni roles, ni SUPER_ADMIN)", () => {
  for (const file of ["components/access/UserOrganizationAccessList.tsx", "components/access/UserAccessDetail.tsx"]) {
    assert.doesNotMatch(source(file), /is_super_admin|ROLE_PERMISSIONS|ASSIGNABLE_ROLES|needsCatalogs|"SUPER_ADMIN"|appUser\??\.roles/, file);
  }

  assert.doesNotMatch(source("components/access/UserOrganizationAccessList.tsx"), /\bfetch\(|authFetch|API_URL/);   // ninguna peticion propia: todo pasa por Grant/Edit y por el servicio
});

test("despues de cada cambio la pagina vuelve a pedir al usuario al backend y la URL no cambia", () => {
  const detail = source("components/access/UserAccessDetail.tsx");
  const list = source("components/access/UserOrganizationAccessList.tsx");

  assert.match(detail, /const refresh = useCallback\(\(\) => setTick\(\(value\) => value \+ 1\), \[\]\);/);
  assert.match(detail, /<UserOrganizationAccessList user=\{user\} options=\{options\} onChanged=\{refresh\} \/>/);
  assert.match(list, /onDone=\{\(message\) => \{\s*setGrantOpen\(false\);\s*setNotice\(message\);\s*onChanged\(\);/);
  assert.doesNotMatch(detail + list, /router\.(push|replace)|history\./);                                    // no se navega al cambiar
});

test("usuario sin organizaciones: la lista dice 0 organizaciones y la pagina ofrece + Agregar organización (inactivo: deshabilitado)", () => {
  const list = source("components/access/UserOrganizationAccessList.tsx");

  assert.match(list, /user\.assignments\.length === 0 \?/);
  assert.match(list, /Este usuario todavía no tiene organizaciones asignadas\./);
  assert.match(list, /disabled=\{!user\.activo \|\| available === 0\}/);
});

test("el componente modal «UserAccessDialog» ya no existe y nada lo referencia", () => {
  assert.equal(existsSync(new URL("../src/components/access/UserAccessDialog.tsx", import.meta.url)), false);

  for (const file of ["components/access/AccessManager.tsx", "components/access/UserAccessDetail.tsx", "components/access/UserOrganizationAccessList.tsx", "app/accesos/page.tsx", "app/accesos/[userId]/page.tsx"]) {
    assert.doesNotMatch(source(file), /UserAccessDialog/, file);
  }
});

test("la pantalla conserva su guarda, el cliente HTTP y los permisos: solo cambia la presentacion", () => {
  const service = source("services/access.ts");

  assert.match(source("components/access/AccessManager.tsx"), /const allowed = canSeeAccessMenu\(appUser\);/);
  assert.match(service, /export const grantOrganization/);
  assert.match(service, /export const changeRole/);
  assert.match(service, /export const revokeOrganization/);
  assert.match(service, /export const addCatalogs/);
  assert.match(service, /export const revokeCatalog/);
  assert.doesNotMatch(service, /batch|multi-access/i);
});

test("agregar usuario sigue registrandolo sin abrir «Conceder acceso»: queda en la lista con 0 organizaciones", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.doesNotMatch(manager, /GrantAccessDialog|setGrantFor/);
  assert.match(manager, /Usa «Configurar» para asignarle organizaciones/);
  assert.match(manager, /setSearchInput\(user\.email\)/);
});

// --- dialogos apilados --------------------------------------------------------------------------------------------------------------------

test("con dialogos apilados solo el de arriba reacciona a Escape y Tab", () => {
  const first = pushDialog();
  const second = pushDialog();

  assert.equal(isTopDialog(first), false);
  assert.equal(isTopDialog(second), true);

  popDialog(second);
  assert.equal(isTopDialog(first), true);

  popDialog(first);
  assert.equal(isTopDialog(first), false);
});

test("Modal y ConfirmDialog solo atienden el teclado cuando son el dialogo de arriba (Escape no cierra varios a la vez)", () => {
  for (const file of ["components/ui/Modal.tsx", "components/ui/ConfirmDialog.tsx"]) {
    const code = source(file);

    assert.match(code, /pushDialog\(\)/, file);
    assert.match(code, /if \(!isTopDialog\(token\)\) \{\s*return;/, file);
    assert.match(code, /popDialog\(token\)/, file);
  }

  assert.doesNotMatch(source("lib/dialogStack.ts"), /fetch\(|react|@\//);                                     // modulo puro
});
