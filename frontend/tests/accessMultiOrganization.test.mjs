// Accesos: conceder acceso a varias organizaciones y barra de filtros compacta (`npm test`). Sin endpoint nuevo: la autorizacion sigue siendo del backend.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { buildUsersQuery } from "../src/lib/accessAdmin.ts";
import { handleCheckboxKeyDown } from "../src/lib/checkboxKeys.ts";
import { handleOptionKeyDown, handleSearchKeyDown } from "../src/lib/multiSelectKeys.ts";
import {
  EMPTY_SELECTION,
  MSG_SELECT_ORGANIZATION,
  applyOrganizationIds,
  clearCatalogs,
  keepOnly,
  planGrants,
  removeOrganization,
  runGrants,
  selectOrganization,
  setOrganizationCatalogs,
  summarizeGrants,
  toggleOrganization,
} from "../src/lib/grantMultiple.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const cat = (id, nombre = id) => ({ catalogo_id: id, nombre });
const ORGS = [
  { organizacion_id: "gasme", nombre: "Gasme", catalogs: [cat("g1", "Catálogo A"), cat("g2", "Catálogo B")] },
  { organizacion_id: "granauto", nombre: "Granauto", catalogs: [cat("r1", "Prueba_2"), cat("r2", "prueba")] },
  { organizacion_id: "mitsubishi", nombre: "Mitsubishi", catalogs: [] },
];

// --- seleccion de organizaciones ------------------------------------------------------------------------------------------------

test("se pueden elegir una, varias y quitar organizaciones, sin repetir", () => {
  let selection = selectOrganization(EMPTY_SELECTION, "gasme");

  selection = selectOrganization(selection, "granauto");
  selection = selectOrganization(selection, "gasme");                                                  // repetida: no se duplica
  assert.deepEqual(selection.organizationIds, ["gasme", "granauto"]);

  selection = toggleOrganization(selection, "mitsubishi");
  assert.deepEqual(selection.organizationIds, ["gasme", "granauto", "mitsubishi"]);

  selection = toggleOrganization(selection, "granauto");                                                // volver a pulsar quita
  assert.deepEqual(selection.organizationIds, ["gasme", "mitsubishi"]);
  assert.deepEqual(applyOrganizationIds(EMPTY_SELECTION, ["a", "b", "a", "c", "b"]).organizationIds, ["a", "b", "c"]);
});

test("quitar una organizacion elimina TAMBIEN sus catalogos elegidos (sin estado huerfano)", () => {
  let selection = applyOrganizationIds(EMPTY_SELECTION, ["gasme", "granauto", "mitsubishi"]);

  selection = setOrganizationCatalogs(selection, "gasme", ["g1"]);
  selection = setOrganizationCatalogs(selection, "granauto", ["r1", "r2"]);
  selection = removeOrganization(selection, "gasme");

  assert.deepEqual(selection.organizationIds, ["granauto", "mitsubishi"]);
  assert.deepEqual(selection.catalogsByOrganization, { granauto: ["r1", "r2"] });
  assert.equal("gasme" in selection.catalogsByOrganization, false);

  // Quitarla desde el selector multiple tambien limpia, y al volver a agregarla empieza vacia.
  const viaSelect = applyOrganizationIds(setOrganizationCatalogs(applyOrganizationIds(EMPTY_SELECTION, ["gasme"]), "gasme", ["g1"]), []);

  assert.deepEqual(viaSelect, EMPTY_SELECTION);
  assert.deepEqual(applyOrganizationIds(viaSelect, ["gasme"]).catalogsByOrganization, {});
});

test("los catalogos son independientes por organizacion y no se mezclan ids ajenos", () => {
  let selection = applyOrganizationIds(EMPTY_SELECTION, ["gasme", "granauto"]);

  selection = setOrganizationCatalogs(selection, "gasme", ["g1"]);
  selection = setOrganizationCatalogs(selection, "granauto", ["r2", "g2"]);                              // g2 es de Gasme: se descarta al planear

  const plan = planGrants({ scoped: true, organizations: ORGS, selection });

  assert.deepEqual(plan.entries, [
    { organizacionId: "gasme", nombre: "Gasme", catalogoIds: ["g1"] },
    { organizacionId: "granauto", nombre: "Granauto", catalogoIds: ["r2"] },
  ]);
  assert.equal(plan.problem, null);
  assert.deepEqual(setOrganizationCatalogs(EMPTY_SELECTION, "no-elegida", ["x"]), EMPTY_SELECTION);       // no se guarda para una organizacion no elegida
});

test("al cambiar de rol se limpian los catalogos pero se conservan las organizaciones; keepOnly descarta lo que ya no se ofrece", () => {
  const selection = setOrganizationCatalogs(applyOrganizationIds(EMPTY_SELECTION, ["gasme", "granauto"]), "gasme", ["g1"]);

  assert.deepEqual(clearCatalogs(selection), { organizationIds: ["gasme", "granauto"], catalogsByOrganization: {} });
  assert.deepEqual(keepOnly(selection, ["granauto"]), { organizationIds: ["granauto"], catalogsByOrganization: {} });
});

// --- reglas del plan --------------------------------------------------------------------------------------------------------------

test("sin organizaciones no se puede conceder: Selecciona al menos una organizacion.", () => {
  for (const scoped of [true, false]) {
    const plan = planGrants({ scoped, organizations: ORGS, selection: EMPTY_SELECTION });

    assert.equal(plan.problem, "Selecciona al menos una organización.");
    assert.equal(plan.problem, MSG_SELECT_ORGANIZATION);
    assert.deepEqual(plan.entries, []);
  }
});

test("VIEWER/EDITOR: cada organizacion necesita al menos un catalogo; ADMIN no lleva catalogos", () => {
  const selection = applyOrganizationIds(EMPTY_SELECTION, ["gasme", "granauto"]);
  const scoped = planGrants({ scoped: true, organizations: ORGS, selection: setOrganizationCatalogs(selection, "gasme", ["g1"]) });

  assert.equal(scoped.problem, "Selecciona al menos un catálogo en: Granauto.");

  const admin = planGrants({ scoped: false, organizations: ORGS, selection });

  assert.equal(admin.problem, null);
  assert.deepEqual(admin.entries.map((entry) => [entry.organizacionId, entry.catalogoIds]), [["gasme", []], ["granauto", []]]);
});

test("una organizacion sin catalogos activos se omite con VIEWER/EDITOR sin bloquear a las demas; con ADMIN se concede", () => {
  const selection = setOrganizationCatalogs(applyOrganizationIds(EMPTY_SELECTION, ["gasme", "mitsubishi"]), "gasme", ["g2"]);
  const scoped = planGrants({ scoped: true, organizations: ORGS, selection });

  assert.equal(scoped.problem, null);
  assert.deepEqual(scoped.entries.map((entry) => entry.organizacionId), ["gasme"]);
  assert.deepEqual(scoped.skipped.map((item) => item.nombre), ["Mitsubishi"]);

  assert.equal(planGrants({ scoped: true, organizations: ORGS, selection: applyOrganizationIds(EMPTY_SELECTION, ["mitsubishi"]) }).problem, "Ninguna de las organizaciones seleccionadas tiene catálogos activos.");
  assert.deepEqual(planGrants({ scoped: false, organizations: ORGS, selection: applyOrganizationIds(EMPTY_SELECTION, ["mitsubishi"]) }).entries.map((entry) => entry.organizacionId), ["mitsubishi"]);
});

// --- envio ---------------------------------------------------------------------------------------------------------------------------------

test("se usa la llamada existente UNA vez por organizacion, en orden, y un fallo no detiene a las demas", async () => {
  const calls = [];
  const entries = [
    { organizacionId: "gasme", nombre: "Gasme", catalogoIds: ["g1"] },
    { organizacionId: "granauto", nombre: "Granauto", catalogoIds: ["r1"] },
    { organizacionId: "mitsubishi", nombre: "Mitsubishi", catalogoIds: [] },
  ];

  const results = await runGrants(
    entries,
    async (entry) => {
      calls.push(entry.organizacionId);

      if (entry.organizacionId === "mitsubishi") throw new Error("403 sin permiso");
    },
    (error) => error.message
  );

  assert.deepEqual(calls, ["gasme", "granauto", "mitsubishi"]);                                         // una por organizacion, sin duplicados
  assert.deepEqual(results.map((result) => [result.nombre, result.ok]), [["Gasme", true], ["Granauto", true], ["Mitsubishi", false]]);
  assert.equal(results[2].error, "403 sin permiso");
});

test("exito total, error parcial y error total se describen por organizacion", () => {
  const ok = (nombre) => ({ organizacionId: nombre.toLowerCase(), nombre, ok: true });
  const bad = (nombre, error = "Error") => ({ organizacionId: nombre.toLowerCase(), nombre, ok: false, error });

  const success = summarizeGrants([ok("Gasme"), ok("Granauto"), ok("Mitsubishi")]);

  assert.equal(success.kind, "success");
  assert.equal(success.message, "Acceso concedido correctamente en 3 organizaciones.");
  assert.equal(summarizeGrants([ok("Gasme")]).message, "Acceso concedido correctamente en 1 organización.");

  const partial = summarizeGrants([ok("Gasme"), ok("Granauto"), bad("Mitsubishi", "Rol no permitido")]);

  assert.equal(partial.kind, "partial");
  assert.match(partial.message, /^Se concedió acceso en 2 de 3 organizaciones\./);                       // ni "todo fallo" ni "todo funciono"
  assert.deepEqual(partial.failed.map((result) => [result.nombre, result.error]), [["Mitsubishi", "Rol no permitido"]]);
  assert.deepEqual(partial.succeededIds, ["gasme", "granauto"]);

  const total = summarizeGrants([bad("Gasme"), bad("Granauto")]);

  assert.equal(total.kind, "failure");
  assert.equal(total.message, "No se pudo conceder el acceso en ninguna organización.");
  assert.equal(total.failed.length, 2);
  assert.match(summarizeGrants([ok("Gasme")], [{ organizacionId: "m", nombre: "Mitsubishi" }]).message, /Omitidas por no tener catálogos activos: Mitsubishi\./);
});

// --- componentes ---------------------------------------------------------------------------------------------------------------------

test("el dialogo: selector multiple, un solo rol para todas, catalogos agrupados por organizacion", () => {
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(grant, /label="Organizaciones"/);
  assert.match(grant, /<MultiSelect[\s\S]*?id="grant_org"/);
  assert.match(grant, /Selecciona\s+organizaciones|placeholder="Seleccionar organizaciones"/);
  assert.equal((grant.match(/<select\b/g) ?? []).length, 1);                                            // solo el del ROL: no hay un rol por organizacion
  assert.match(grant, /grantOrganization\(\{ usuarioId: user\.usuario_id, organizacionId: entry\.organizacionId, rol, catalogoIds: entry\.catalogoIds \}\)/);   // el MISMO rol en cada llamada
  assert.match(grant, /chosen\.map\(\(org\) => \(\s*<section key=\{org\.organizacion_id\} aria-label=\{`Catálogos de \$\{org\.nombre\}`\}>/);
  assert.match(grant, /<CatalogPicker[\s\S]*?catalogs=\{org\.catalogs\}/);                               // y la regla de «sin catalogos activos» la da CatalogPicker
  assert.match(source("components/access/CatalogPicker.tsx"), /Esta organización no tiene catálogos activos\./);
});

test("proteccion de doble envio, carga y modal que no se cierra a medias", () => {
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(grant, /if \(inFlight\.current \|\| !user \|\| plan\.problem\) \{\s*return;\s*\}/);
  assert.match(grant, /inFlight\.current = true;/);
  assert.match(grant, /inFlight\.current = false;/);
  assert.match(grant, /disabled=\{saving \|\| plan\.problem !== null\}/);
  assert.match(grant, /\{saving \? "Concediendo\.\.\." : "Conceder acceso"\}/);
  assert.match(grant, /onClose=\{saving \? \(\) => undefined : onClose\}/);
  assert.match(grant, /<button type="button" onClick=\{onClose\} disabled=\{saving\}/);
});

test("exito cierra y refresca; error parcial deja abierto lo que fallo y refresca la tabla; error total conserva todo", () => {
  const grant = source("components/access/GrantAccessDialog.tsx");
  const manager = source("components/access/AccessManager.tsx");

  assert.match(grant, /if \(summary\.kind === "success"\) \{\s*onDone\(summary\.message\);\s*return;\s*\}/);
  assert.match(grant, /summary\.succeededIds\.reduce\(\(state, id\) => removeOrganization\(state, id\), previous\)/);   // lo ya concedido no se repite al reintentar
  assert.match(grant, /onPartial\?\.\(\);/);
  assert.match(grant, /role="alert"[\s\S]*?outcome\.failed\.map/);
  assert.doesNotMatch(grant.slice(grant.indexOf("setOutcome(summary)"), grant.indexOf("return (\n    <Modal")), /setSelection\(EMPTY_SELECTION\)|setRol\(|clearCatalogs/);   // total: no se borra nada
  assert.match(manager, /onDone=\{\(message\) => \{\s*setGrantFor\(null\);\s*setNotice\(message\);\s*refresh\(\);/);
  assert.match(manager, /onPartial=\{refresh\}/);
});

test("el servicio conserva el endpoint y el payload de siempre (sin batch ni endpoint nuevo)", () => {
  const service = source("services/access.ts");

  assert.match(service, /"\/organizations",\s*json\("POST", \{\s*usuario_id: input\.usuarioId,\s*organizacion_id: input\.organizacionId,\s*rol: input\.rol,\s*catalogo_ids: input\.catalogoIds,\s*\}\)/);
  assert.doesNotMatch(service + source("lib/grantMultiple.ts"), /batch|multi-access|organizaciones: \[|organization_ids/i);
  assert.doesNotMatch(source("lib/grantMultiple.ts"), /fetch\(|authFetch|API_URL/);                       // la logica es pura; la red sigue en el servicio
});

test("el selector multiple: chips con aria-label, buscador, Escape sin cerrar el dialogo, sin colores fijos", () => {
  const multi = source("components/ui/MultiSelect.tsx");

  assert.match(multi, /aria-label=\{`Quitar \$\{option\.label\}`\}/);
  assert.match(multi, /role="listbox" aria-multiselectable="true"/);
  assert.match(multi, /role="option"/);
  assert.match(multi, /options\.length >= searchFrom/);
  assert.match(multi, /event\.key === "Escape" && open/);
  assert.match(multi, /event\.nativeEvent\.stopImmediatePropagation\(\)/);                               // el Escape de la lista no cierra el Modal
  assert.match(multi, /aria-haspopup="listbox"/);
  assert.match(multi, /aria-expanded=\{open\}/);
  assert.doesNotMatch(multi, /<select\b|bg-white|text-black|bg-gray-|#[0-9a-fA-F]{3,6}\b/);              // ni <select multiple> ni colores fijos: sirve en claro y oscuro
});

test("el modal crece moderadamente, el cuerpo hace scroll y los botones quedan fuera", () => {
  const modal = source("components/ui/Modal.tsx");
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(modal, /size === "lg" \? "max-w-2xl" : "max-w-xl"/);
  assert.match(grant, /size="lg"/);

  const scrollArea = grant.slice(grant.indexOf("max-h-[55vh]"), grant.indexOf("Cancelar"));

  assert.doesNotMatch(scrollArea.slice(0, scrollArea.lastIndexOf("</div>")), /type="submit"/);          // el boton de enviar no esta dentro del area con scroll
  assert.ok(grant.indexOf('type="submit"') > grant.indexOf("max-h-[55vh]"));
});

// --- barra de filtros -------------------------------------------------------------------------------------------------------------------

test("barra compacta: buscador flexible + 3 filtros de ancho fijo con la misma altura y el boton a la derecha", () => {
  const manager = source("components/access/AccessManager.tsx");

  assert.match(manager, /<div role="search" className="flex flex-wrap items-center gap-3">/);
  assert.match(manager, /inputClassName="h-10"/);
  assert.match(manager, /order-1 max-w-none! sm:min-w-\[14rem\] sm:flex-1 xl:min-w-\[17\.5rem\] xl:max-w-md!/);   // buscador: flexible, minimo 280 px en escritorio
  assert.match(manager, /h-10 min-w-0 flex-1 basis-40 sm:w-52 sm:flex-none xl:order-2/);                                                          // organizacion: 208 px
  assert.match(manager, /basis-32 sm:w-36 sm:flex-none/);                                                          // rol: 144 px
  assert.match(manager, /basis-36 sm:w-44 sm:flex-none/);                                                          // estado: 176 px
  assert.equal((manager.match(/\$\{inputClass\} h-10/g) ?? []).length, 3);                                 // misma altura en los tres selects
  assert.match(manager, /order-3 flex w-full flex-wrap gap-3 xl:contents/);                                   // los 3 filtros forman un grupo\n  assert.match(manager, /order-4 h-10 w-full sm:order-2 sm:ml-auto sm:w-auto xl:order-3/);                            // Agregar usuario al extremo derecho (junto al buscador en tablet, a todo el ancho en movil)
});

test("los filtros conservan sus etiquetas y su logica (organizacion, rol, estado, busqueda y pagina)", () => {
  const manager = source("components/access/AccessManager.tsx");

  for (const label of ["Todas las organizaciones", "Todos los roles", "Cualquier estado"]) {
    assert.ok(manager.includes(label), label);
  }

  for (const aria of ["Filtrar por organización", "Filtrar por rol", "Filtrar por estado", "Buscar por nombre o correo"]) {
    assert.ok(manager.includes(`aria-label="${aria}"`), aria);
  }

  assert.match(manager, /getAccessUsers\(\{ search, organizationId, rol, estado, page \}, controller\.signal\)/);
  assert.equal((manager.match(/setPage\(1\)/g) ?? []).length, 4);                                         // cada filtro y la busqueda reinician la pagina

  assert.equal(buildUsersQuery({}), "page_size=25");
  assert.equal(buildUsersQuery({ search: " Miguel ", organizationId: "granauto", rol: "ADMIN", estado: "activo" }), "search=Miguel&organization_id=granauto&rol=ADMIN&estado=activo&page_size=25");
  assert.equal(buildUsersQuery({ rol: "VIEWER", estado: "inactivo" }), "rol=VIEWER&estado=inactivo&page_size=25");
  assert.equal(buildUsersQuery({ organizationId: "gasme", rol: "EDITOR" }), "organization_id=gasme&rol=EDITOR&page_size=25");
});

test("los permisos no cambian: misma guarda de acceso y el dialogo no decide roles", () => {
  const manager = source("components/access/AccessManager.tsx");
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(manager, /const allowed = canSeeAccessMenu\(appUser\);/);
  assert.doesNotMatch(grant + source("components/ui/MultiSelect.tsx") + source("lib/grantMultiple.ts"), /uiPermissions|<Can|is_super_admin|appUser|effectiveRole/);
  assert.match(grant, /options\.organizations\.filter\(\(org\) => !excludeOrganizationIds\.includes\(org\.organizacion_id\)\)/);   // solo lo que el backend ofrece
});

test("el selector multiple avisa de UN valor a alternar y el dialogo actualiza de forma funcional (varios clics seguidos no se pisan)", () => {
  const multi = source("components/ui/MultiSelect.tsx");
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(multi, /onToggle: \(value: string\) => void;/);
  assert.doesNotMatch(multi, /onChange\(/);
  assert.match(grant, /onToggle=\{\(id\) => \{\s*setTouched\(true\);\s*setSelection\(\(previous\) => toggleOrganization\(previous, id\)\);\s*\}\}/);
  assert.match(multi, /chosen\.length === 1 \? \(noun \?\? "seleccionada"\) : \(nounPlural \?\? "seleccionadas"\)/);
});

// --- Enter en el buscador del selector no envia el formulario ----------------------------------------------------------------------------

// Modelo del navegador: Enter en un campo de texto dentro de un formulario valido lo envia (envio implicito) A MENOS que el keydown se cancele.
function press(key, handler) {
  const submit = { calls: 0 };
  const event = { key, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };

  handler(event);

  if (key === "Enter" && !event.defaultPrevented) {
    submit.calls += 1;                                                                                  // envio implicito del formulario
  }

  return { submit, event };
}

test("formulario valido + lista abierta + foco en el buscador + Enter: el formulario NO se envia", () => {
  const { submit, event } = press("Enter", handleSearchKeyDown);

  assert.equal(event.defaultPrevented, true);
  assert.equal(submit.calls, 0);                                                                        // 0 envios => 0 llamadas a POST /access/organizations
});

test("sin el fix, Enter en el buscador SI enviaria (el modelo detecta la regresion)", () => {
  assert.equal(press("Enter", () => {}).submit.calls, 1);
});

test("otras teclas en el buscador siguen su curso: escribir, Tab y Escape no se cancelan", () => {
  for (const key of ["a", "Backspace", "Tab", "Escape", "ArrowDown", " "]) {
    assert.equal(press(key, handleSearchKeyDown).event.defaultPrevented, false, key);
  }
});

test("Enter o Espacio sobre una opcion enfocada la alterna una vez y no envia el formulario", () => {
  for (const key of ["Enter", " "]) {
    let toggled = 0;
    const { submit, event } = press(key, (e) => handleOptionKeyDown(e, () => { toggled += 1; }));

    assert.equal(toggled, 1, key);
    assert.equal(event.defaultPrevented, true, key);
    assert.equal(submit.calls, 0, key);
  }
});

test("Tab y Escape sobre una opcion no la alternan (Escape lo gestiona el contenedor y Tab navega)", () => {
  for (const key of ["Tab", "Escape", "a"]) {
    let toggled = 0;

    handleOptionKeyDown({ key, preventDefault() {} }, () => { toggled += 1; });
    assert.equal(toggled, 0, key);
  }
});

// --- Enter sobre un checkbox de catalogo no envia el formulario --------------------------------------------------------------------------

test("formulario valido + checkbox de catalogo enfocado + Enter: el formulario NO se envia", () => {
  const { submit, event } = press("Enter", handleCheckboxKeyDown);

  assert.equal(event.defaultPrevented, true);
  assert.equal(submit.calls, 0);
});

test("sin el fix, Enter sobre el checkbox SI enviaria (el modelo detecta la regresion)", () => {
  assert.equal(press("Enter", () => {}).submit.calls, 1);
});

test("Espacio, Tab, Escape y flechas sobre el checkbox no se cancelan: Espacio sigue alternandolo de forma nativa", () => {
  for (const key of [" ", "Tab", "Escape", "ArrowDown", "a"]) {
    const { submit, event } = press(key, handleCheckboxKeyDown);

    assert.equal(event.defaultPrevented, false, key);
    assert.equal(submit.calls, 0, key);                                                                 // solo Enter provoca el envio implicito
  }
});

test("el arreglo del checkbox vive en CatalogPicker (origen del evento): sin onClick artificial, sin stopPropagation y sin tocar el formulario padre", () => {
  const picker = source("components/access/CatalogPicker.tsx");
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(picker, /onKeyDown=\{handleCheckboxKeyDown\}/);
  assert.match(picker, /onChange=\{\(\) => onChange\(toggleId\(selected, catalog\.catalogo_id\)\)\}/);   // la semantica nativa (change) se conserva
  assert.doesNotMatch(picker, /stopPropagation|\.click\(\)|onClick/);
  assert.doesNotMatch(grant, /onKeyDown/);                                                              // sin manejador global sobre el formulario
  assert.doesNotMatch(source("lib/checkboxKeys.ts"), /fetch\(|authFetch|API_URL/);
});

test("el arreglo vive en MultiSelect (origen del evento): sin stopPropagation indiscriminado ni cambios en el formulario padre", () => {
  const multi = source("components/ui/MultiSelect.tsx");
  const grant = source("components/access/GrantAccessDialog.tsx");

  assert.match(multi, /onKeyDown=\{handleSearchKeyDown\}/);
  assert.match(multi, /onKeyDown=\{\(event\) => handleOptionKeyDown\(event, \(\) => onToggle\(option\.value\)\)\}/);
  assert.equal((multi.match(/stopPropagation\(\)/g) ?? []).length, 1);                                  // solo en el Escape del contenedor
  assert.match(multi, /event\.key === "Escape" && open/);                                               // Escape: primero cierra la lista
  assert.match(grant, /if \(inFlight\.current \|\| !user \|\| plan\.problem\) \{\s*return;\s*\}/);        // el envio del padre no se toco
  assert.doesNotMatch(source("lib/multiSelectKeys.ts"), /fetch\(|authFetch|API_URL/);
});
