// Rediseño funcional (resumen compacto, alta en pagina completa, edicion en ventana, importador con confirmacion) y no solicitar lo que aun no esta migrado (`npm test`).
// Evidencia: UNIT TEST (logica pura, render estatico y guardas sobre el codigo fuente). Nada de esto autoriza: lo decide el backend.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { SUMMARY_CATALOG_LIMIT, catalogsToShow } from "../src/lib/dashboard.ts";
import { serverAcceptsView } from "../src/lib/lastView.ts";
import { LIST_CONTEXT_TTL_MS, RESTORE_PARAM, saveListContext, takeListContext, withRestore } from "../src/lib/listContext.ts";
import { newRecordHref, safeReturnTo } from "../src/lib/returnTo.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const { confirmationTotals } = await loadTsx("@/lib/importPreview");
const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const memory = () => {
  const data = new Map();

  return { getItem: (key) => data.get(key) ?? null, setItem: (key, value) => void data.set(key, value), removeItem: (key) => void data.delete(key), size: () => data.size };
};

// ---- 503: lo que depende de tablas sin migrar no se solicita ----

test("ultimo filtro: solo se envia al servidor cuando el confirmo que lo guarda (sin su tabla no hay peticion)", () => {
  assert.equal(serverAcceptsView({ available: true, state: "none", definition: null, age_seconds: null }), true);
  assert.equal(serverAcceptsView({ available: false, state: "none", definition: null, age_seconds: null }), false);   // Usuarios sin migrar
  assert.equal(serverAcceptsView(null), false);                                                                      // lectura fallida: no se adivina

  const panel = source("components/SavedFilters.tsx");

  assert.equal(panel.match(/serverViewRef\.current = serverAcceptsView\(server\)/g).length, 2);                       // al abrir y al volver a la pestana
  assert.equal(panel.match(/if \(serverViewRef\.current && ownsSession/g).length, 2);                                  // publicar al pausar y al descargar
  assert.doesNotMatch(panel, /catch \(\) \{\s*\}/);                                                                    // ningun error inesperado se silencia aqui
});

test("foto de perfil: el hook no pide nada si el servidor no tiene almacenamiento de perfiles; el aviso de disponibilidad sale de las opciones", () => {
  const hook = source("components/access/useUserPhoto.ts");

  assert.match(hook, /enabled = true/);
  assert.match(hook, /if \(!enabled\) \{\s*return;/);
  assert.match(source("components/access/UserAccessDetail.tsx"), /useUserPhoto\(userId, tick, options\?\.profiles_available === true\)/);
  assert.match(source("lib/accessAdmin.ts"), /profiles_available\?: boolean;/);
});

// ---- Resumen ----

test("resumen de organizacion: el recuadro muestra los primeros cinco catalogos en su orden, con 0, 1, 5 y mas de 5", () => {
  const list = (n) => Array.from({ length: n }, (_, index) => ({ catalogo_id: `c${index + 1}` }));

  assert.equal(SUMMARY_CATALOG_LIMIT, 5);
  assert.deepEqual(catalogsToShow(list(0)), []);
  assert.deepEqual(catalogsToShow(list(1)).map((item) => item.catalogo_id), ["c1"]);
  assert.equal(catalogsToShow(list(5)).length, 5);
  assert.deepEqual(catalogsToShow(list(8)).map((item) => item.catalogo_id), ["c1", "c2", "c3", "c4", "c5"]);          // orden original, sin reordenar
});

test("el recuadro reutiliza las acciones del listado, sin consultas por catalogo, y respeta permisos", () => {
  const box = source("components/dashboard/CatalogsBox.tsx");
  const page = source("app/organizations/[organizationId]/dashboard/page.tsx");

  assert.match(box, /<Can organizationId=\{organizationId\} capability="WRITE_RECORDS">\s*\{catalog\.puede_capturar === true && \(/);
  assert.match(box, /<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">/);
  assert.match(box, /<QuickExportButton/);
  assert.match(box, /Ver todos los catálogos/);
  assert.match(box, /catalogsToShow\(catalogs\)/);
  assert.doesNotMatch(box, /await |fetch\(|authFetch/);                                                              // es solo una vista
  assert.equal(page.match(/getCatalogs\(organizationId, true, true\)/g).length, 1);                                   // una lectura, en paralelo con el resumen
  assert.match(page, /Promise\.all\(\[\s*getDashboard\(organizationId\),/);
  // Orden: indicadores, favoritos y frecuentes, recuadro de catalogos, ultimas modificaciones y actividad.
  const order = ["aria-label=\"Indicadores\"", "aria-label=\"Favoritos y frecuentes\"", "<CatalogsBox", "Últimas modificaciones"].map((text) => page.indexOf(text));

  assert.deepEqual([...order].sort((a, b) => a - b), order);
  assert.ok(order.every((index) => index > 0));
});

test("indicadores compactos: con icono van en una fila (icono, cifra y etiqueta); sin icono conservan su presentacion; null sigue siendo «No disponible»", async () => {
  const { default: StatCard } = await loadTsx("@/components/ui/StatCard");
  const { Library } = await import("lucide-react");

  const compact = renderToStaticMarkup(createElement(StatCard, { label: "Catálogos disponibles", value: 5, icon: Library }));
  const plain = renderToStaticMarkup(createElement(StatCard, { label: "Catálogos disponibles", value: 5 }));
  const missing = renderToStaticMarkup(createElement(StatCard, { label: "Usuarios activos", value: null, icon: Library }));

  assert.match(compact, /<svg[^>]*aria-hidden="true"/);
  assert.match(compact, />5</);
  assert.match(compact, /py-2\.5/);
  assert.doesNotMatch(plain, /<svg/);
  assert.match(plain, /p-4/);
  assert.match(missing, /No disponible/);
  assert.doesNotMatch(missing, />0</);
});

// ---- Alta en pagina completa ----

test("el origen del alta solo admite rutas internas de la misma organizacion", () => {
  const org = "org-1";

  assert.equal(safeReturnTo(`/organizations/${org}/dashboard`, org), `/organizations/${org}/dashboard`);
  assert.equal(safeReturnTo(`/organizations/${org}`, org), `/organizations/${org}`);
  assert.equal(safeReturnTo(`/organizations/${org}/catalogs/c1?restaurar=1`, org), `/organizations/${org}/catalogs/c1?restaurar=1`);
  assert.equal(safeReturnTo(["/organizations/org-1/dashboard", "/otro"], org), `/organizations/${org}/dashboard`);
  assert.equal(safeReturnTo("/organizations/otra/dashboard", org), null);
  assert.equal(safeReturnTo("https://malo.example/organizations/org-1", org), null);
  assert.equal(safeReturnTo("//malo.example", org), null);
  assert.equal(safeReturnTo(`/organizations/${org}/../otra`, org), null);
  assert.equal(safeReturnTo("/organizations/org-1\\x", org), null);
  assert.equal(safeReturnTo("", org), null);
  assert.equal(safeReturnTo(undefined, org), null);
  assert.equal(safeReturnTo(`/organizations/${org}/${"a".repeat(500)}`, org), null);

  assert.equal(newRecordHref(org, "c1"), "/organizations/org-1/catalogs/c1/new");
  assert.equal(newRecordHref(org, "c1", "/organizations/org-1/dashboard"), "/organizations/org-1/catalogs/c1/new?volver=%2Forganizations%2Forg-1%2Fdashboard");
});

test("las tres entradas de «Nuevo registro» abren la pagina completa; no queda captura rapida en ventana", () => {
  const summary = source("components/dashboard/CatalogsBox.tsx");
  const list = source("app/organizations/[organizationId]/page.tsx");
  const button = source("components/NewRecordButton.tsx");
  const catalogPage = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(summary, /href=\{newRecordHref\(organizationId, catalog\.catalogo_id, origin\)\}/);
  assert.equal(list.match(/newRecordHref\(organizationId, catalog\.catalogo_id, `\/organizations\/\$\{organizationId\}`\)/g).length, 2);
  assert.match(button, /<Link\s+href=\{newRecordHref\(organizationId, catalogId, origin\)\}/);
  assert.doesNotMatch(button, /preventDefault|Modal/);
  assert.doesNotMatch(catalogPage, /QuickCapture/);
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/new/page.tsx"), /safeReturnTo\(\(await searchParams\)\.volver, organizationId\)/);
  // Superficie de trabajo (AI DS sección 21): tarjeta de 720 px hasta 6 campos de datos y de 960 px si hay más, alineada a la izquierda.
  const newPage = source("app/organizations/[organizationId]/catalogs/[catalogId]/new/page.tsx");
  const surfaceRule = source("lib/recordSurface.ts");
  assert.match(surfaceRule, /NARROW_SURFACE_MAX_FIELDS = 6/);
  assert.match(surfaceRule, /"max-w-180"/);
  assert.match(surfaceRule, /"max-w-240"/);
  assert.match(newPage, /recordSurface\(schema\.fields\)/);
  assert.match(newPage, /<div className=\{surface\.className\}[^>]*>\s*<RecordCapture/);
  // Editar registro (URL directa) usa la misma regla; la ventana de edición es ya una superficie y no lleva otra tarjeta.
  const editPage = source("app/organizations/[organizationId]/catalogs/[catalogId]/records/[registroId]/edit/page.tsx");
  assert.match(editPage, /recordSurface\(schema\.fields\)/);
  assert.match(editPage, /<div className=\{surface\.className\}[^>]*>\s*<DynamicRecordForm/);
  assert.doesNotMatch(editPage, /<PageContainer medium>/);
  assert.match(source("components/RecordCapture.tsx"), /router\.push\(form\.returnTo \?\? /);
  assert.match(source("components/DynamicRecordForm.tsx"), /router\.push\(returnTo \?\? /);                           // Cancelar vuelve al origen
});

test("formulario: secciones con titulo arriba, hasta 3 columnas (2 en tablet, 1 en movil), pie siempre accesible y «agregar otro» con formulario nuevo", () => {
  const form = source("components/DynamicRecordForm.tsx");

  assert.match(form, /grid gap-x-5 gap-y-4 @\[35rem\]:grid-cols-2 \$\{stacked \? "" : `\[@media\(min-height:880px\)\]:gap-y-6 \$\{dataFields\.length <= 4 \? "" : "@\[62rem\]:grid-cols-3"\}`\}/);
  assert.doesNotMatch(form, /layout=\{imageFields\.length > 0 \? "stack" : "split"\}/);
  assert.match(form, /<FormActions sticky card=\{!stacked\}>/);
  // El formulario de pagina va dentro de un recuadro blanco (tarjeta del sistema); el modal conserva su superficie sin tarjetas anidadas.
  assert.match(form, /className=\{stacked \? "space-y-6" : "rounded-lg border border-line bg-surface"\}/);
  assert.match(form, /className=\{stacked \? "space-y-6" : "space-y-6 p-5 sm:p-6 \[@media\(min-height:880px\)\]:sm:p-8"\}/);
  assert.match(source("components/ui/FormActions.tsx"), /card \? `\$\{sticky \? "sticky bottom-0 z-10 " : ""\}rounded-b-lg border-t border-line bg-surface-alt/);
  assert.match(source("components/ui/FormActions.tsx"), /sticky bottom-0/);
  assert.match(source("components/RecordCapture.tsx"), /key=\{round\}/);                                              // nada del registro anterior se arrastra
});

test("posicion de la lista al volver de «Nuevo registro»: pagina y desplazamiento, una sola vez y con caducidad", () => {
  const store = memory();
  const now = 1_000_000;

  saveListContext(store, "c1", { page: 3, viewKey: "vista" }, now);
  saveListContext(store, "c1", { scrollY: 420 }, now + 10);

  const taken = takeListContext(store, "c1", now + 20);

  assert.deepEqual([taken.page, taken.viewKey, taken.scrollY], [3, "vista", 420]);
  assert.equal(takeListContext(store, "c1", now + 30), null);                                                          // se recupera una sola vez
  assert.equal(store.size(), 0);

  saveListContext(store, "c1", { page: 2, viewKey: "v" }, now);
  assert.equal(takeListContext(store, "c1", now + LIST_CONTEXT_TTL_MS + 1), null);                                     // caducado

  store.setItem("catalog-manager:list-context:c2", "no es json");
  assert.equal(takeListContext(store, "c2", now), null);

  store.setItem("catalog-manager:list-context:c3", JSON.stringify({ page: 0, viewKey: "v", scrollY: -5, savedAt: now }));
  assert.equal(takeListContext(store, "c3", now), null);                                                               // valores invalidos

  assert.equal(withRestore("/organizations/o/catalogs/c"), `/organizations/o/catalogs/c?${RESTORE_PARAM}=1`);
  assert.equal(withRestore("/x?a=1"), `/x?a=1&${RESTORE_PARAM}=1`);
});

// ---- Edicion en ventana ----

test("editar abre una ventana sobre la lista y conserva la ruta directa; el formulario es el mismo", () => {
  const table = source("components/RecordsTable.tsx");
  const dialog = source("components/RecordEditDialog.tsx");

  assert.match(table, /<EditRecordLink\s+href=\{`\/organizations\/\$\{organizationId\}\/catalogs\/\$\{catalogId\}\/records\/\$\{registroId\}\/edit`\}/);
  assert.match(dialog, /event\.ctrlKey \|\| event\.metaKey \|\| event\.shiftKey \|\| event\.altKey/);                  // abrir en otra pestana sigue funcionando
  assert.match(dialog, /title = form\.historic \? "Corregir versión" : "Editar registro"/);
  assert.match(dialog, /description=\{target \? `\$\{catalogName\} · \$\{target\.label\}` : undefined\}/);
  assert.match(dialog, /mode="edit"/);
  assert.match(dialog, /stacked/);                                                                                       // hasta 2 columnas, 1 en movil
  assert.match(dialog, /closeOnOverlay=\{false\}/);
  assert.match(dialog, /onClose=\{\(\) => requestLeave\(close\)\}/);                                                     // cambios sin guardar: pregunta
  assert.match(dialog, /router\.refresh\(\)/);                                                                           // el registro se refresca; filtros y pagina viven en el cliente
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/records/[registroId]/edit/page.tsx"), /mode="edit"/);
});

// ---- Importador ----

test("importador: la confirmacion muestra lo que se procesara y solo con algo procesable; un solo clic importa", () => {
  const validation = (insert, update, duplicates, errors, blocked = false) => ({ bloqueado: blocked, registros_a_insertar: insert, registros_a_actualizar: update, duplicados_omitidos: duplicates, filas_omitidas: errors, duplicados: [], errores: [] });

  assert.equal(confirmationTotals(validation(10, 3, 2, 1)).total, 13);                                                   // duplicados y errores no se procesan
  assert.equal(confirmationTotals(validation(0, 0, 4, 2)).total, 0);

  const form = source("components/ImportRecordsForm.tsx");

  assert.match(form, /title="Confirmar importación"/);
  assert.match(form, /confirmLabel="Confirmar importación"/);
  assert.match(form, /loading=\{saving\}/);                                                                              // el dialogo no se cierra mientras importa
  assert.match(form, /onConfirm=\{\(\) => pendingFile && runImport\(pendingFile\)\}/);                                   // un clic: importa
  assert.doesNotMatch(form, /Actualizar y continuar/);                                                                   // sin segunda confirmacion encadenada
  assert.match(form, /submitGuard\.tryStart\(\)/);
  assert.match(form, /addEventListener\("beforeunload"/);
  assert.match(form, /confirmationTotals\(review\)\.total === 0/);                                                       // nada procesable: no se confirma
  assert.match(form, /ValidationSummary validation=\{review\}/);                                                         // el detalle por fila se conserva
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/import/page.tsx"), /catalogName=\{schema\.catalog\.nombre\}/);
});

test("superficies de trabajo: importador y formularios de configuracion van en una sola tarjeta blanca con pie integrado", () => {
  const importer = source("components/ImportRecordsForm.tsx");
  assert.match(importer, /className="rounded-lg border border-line bg-surface" data-work-surface="import"/);
  assert.equal((importer.match(/<FormActions card>/g) ?? []).length, 2, "formulario y resultado llevan el pie integrado");
  assert.equal((importer.match(/\{stepper\}/g) ?? []).length, 2, "el indicador de pasos esta dentro de la tarjeta");
  assert.doesNotMatch(importer, /<FormActions>/);
  for (const [file, surface] of [["NewCatalogFieldForm", "fields-new"], ["EditCatalogFieldForm", "fields-edit"], ["OrganizationForm", "organization"]]) {
    const src = source(`components/${file}.tsx`);
    assert.match(src, new RegExp(`rounded-lg border border-line bg-surface"[\\s\\S]{0,40}data-work-surface="${surface}"`), file);
    assert.match(src, /<FormActions card>/, file);
    assert.match(src, /space-y-6 p-5 sm:p-6/, file);
  }
});

test("alta: pocos campos usan dos columnas y el espacio vertical crece solo con pantallas altas", () => {
  const form = source("components/DynamicRecordForm.tsx");
  assert.match(form, /data-field-grid=\{dataFields\.length <= 4 \? "few" : "many"\}/);
  assert.match(form, /\[@media\(min-height:880px\)\]:sm:p-8/);
  assert.doesNotMatch(form, /min-h-\[|h-screen/);
});
