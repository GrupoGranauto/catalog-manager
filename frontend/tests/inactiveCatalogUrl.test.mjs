// INACTIVE-CATALOG-URL-UX (`npm test`): URL directa de un catalogo inactivo, inexistente o fuera de alcance. Se prueba el comportamiento observable: la decision (funcion pura con dependencias
// simuladas), el HTML de la pantalla y, por el codigo fuente, que TODAS las rutas del catalogo usan la misma verificacion.
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  apiErrorStatus,
  findCatalogById,
  isRedirectTo,
  resolveCatalogSchema,
  settle,
} from "../src/lib/catalogAvailability.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

// La presentacion se renderiza sin sesion ni shell (CatalogUnavailable la envuelve con Can, ReactivateCatalogButton y el titulo de la miga de pan, que dependen del contexto de la app).
const { default: CatalogUnavailableView } = await loadTsx("@/components/CatalogUnavailableView");

const ORG = "11111111-1111-4111-8111-111111111111";
const ACTIVE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const INACTIVE = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const MISSING = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
const DENIED = "/acceso-denegado";

const apiError = (status) => new Error(`Error API: ${status} ${status === 404 ? "Not Found" : "x"}`);
const redirectError = (target) => Object.assign(new Error("NEXT_REDIRECT"), { digest: `NEXT_REDIRECT;replace;${target};307;` });

// Un backend simulado con la semantica real: el esquema de un catalogo inactivo o inexistente es 404 (indistinguibles) y la lista de inactivos la decide el backend por rol.
function world({ inactiveList = [{ catalogo_id: INACTIVE, nombre: "Ventas 2023" }], listError = null, schemaError = null } = {}) {
  const calls = { schema: 0, inactive: 0 };

  return {
    calls,
    dependencies: {
      accessDeniedPath: DENIED,
      getSchema: async (catalogId) => {
        calls.schema += 1;

        if (schemaError) {
          throw schemaError;
        }

        if (catalogId === ACTIVE) {
          return { catalog: { catalogo_id: ACTIVE, nombre: "Activo" }, fields: [] };
        }

        throw apiError(404);
      },
      getInactiveCatalogs: async () => {
        calls.inactive += 1;

        if (listError) {
          throw listError;
        }

        return { data: inactiveList };
      },
    },
  };
}

// ---------- catalogo activo: sin cambios ----------

test("catalogo activo: devuelve el esquema y NO hace ninguna lectura extra", async () => {
  const { dependencies, calls } = world();
  const result = await resolveCatalogSchema(dependencies, ORG, ACTIVE);

  assert.equal(result.status, "ok");
  assert.equal(result.schema.catalog.nombre, "Activo");
  assert.deepEqual(calls, { schema: 1, inactive: 0 });
});

// ---------- inactivo ----------

test("catalogo inactivo que el usuario puede ver: estado inactive con su nombre", async () => {
  const { dependencies, calls } = world();
  const result = await resolveCatalogSchema(dependencies, ORG, INACTIVE);

  assert.deepEqual(result, { status: "inactive", name: "Ventas 2023" });
  assert.deepEqual(calls, { schema: 1, inactive: 1 });
});

test("la lista de inactivos NO incluye el id: no disponible (inexistente, de otra organizacion o fuera del alcance de VIEWER/EDITOR)", async () => {
  // VIEWER/EDITOR: el backend filtra la lista a sus catalogos asignados (nunca inactivos) y llega vacia.
  const empty = await resolveCatalogSchema(world({ inactiveList: [] }).dependencies, ORG, INACTIVE);
  const missing = await resolveCatalogSchema(world().dependencies, ORG, MISSING);

  assert.deepEqual(empty, { status: "unavailable" });
  assert.deepEqual(missing, { status: "unavailable" });
  // Inactivo-sin-permiso, inexistente y fuera de alcance son EXACTAMENTE el mismo resultado: no hay fuga de existencia.
  assert.deepEqual(empty, missing);
});

test("sin acceso a la organizacion (403 convertido en redireccion a acceso denegado, o 403/404): no disponible, sin revelar nada", async () => {
  for (const listError of [redirectError(DENIED), apiError(403), apiError(404)]) {
    const result = await resolveCatalogSchema(world({ listError }).dependencies, ORG, INACTIVE);

    assert.deepEqual(result, { status: "unavailable" });
  }

  const missing = await resolveCatalogSchema(world({ listError: redirectError(DENIED) }).dependencies, ORG, MISSING);

  assert.deepEqual(missing, { status: "unavailable" });
});

test("el resultado de un catalogo inactivo de OTRA organizacion es el mismo que el de uno inexistente", async () => {
  // La URL trae la organizacion A; el catalogo inactivo es de B: no esta en la lista de inactivos de A.
  const otherOrganization = await resolveCatalogSchema(world({ inactiveList: [{ catalogo_id: "dddddddd-dddd-4ddd-8ddd-dddddddddddd", nombre: "Otro" }] }).dependencies, ORG, INACTIVE);
  const missing = await resolveCatalogSchema(world().dependencies, ORG, MISSING);

  assert.deepEqual(otherOrganization, missing);
});

// ---------- errores que NO se reinterpretan ----------

test("redireccion de sesion/acceso del propio esquema y errores 5xx: siguen su camino de siempre", async () => {
  for (const schemaError of [redirectError("/login"), redirectError(DENIED), redirectError("/login?acceso=denegado"), apiError(500), apiError(429)]) {
    const { dependencies, calls } = world({ schemaError });

    await assert.rejects(() => resolveCatalogSchema(dependencies, ORG, INACTIVE), (error) => error === schemaError);
    assert.equal(calls.inactive, 0, "ni siquiera se consulta la lista de inactivos");
  }
});

test("un fallo 5xx al consultar la lista de inactivos no se disfraza de 'no encontrado'", async () => {
  const listError = apiError(500);

  await assert.rejects(() => resolveCatalogSchema(world({ listError }).dependencies, ORG, INACTIVE), (error) => error === listError);

  // Tampoco una redireccion a otra ruta (sesion vencida durante la lectura).
  const login = redirectError("/login");

  await assert.rejects(() => resolveCatalogSchema(world({ listError: login }).dependencies, ORG, INACTIVE), (error) => error === login);
});

// ---------- piezas puras ----------

test("apiErrorStatus, isRedirectTo, findCatalogById y settle", async () => {
  assert.equal(apiErrorStatus(apiError(404)), 404);
  assert.equal(apiErrorStatus(new Error("otra cosa")), null);
  assert.equal(apiErrorStatus("Error API: 404"), null);

  assert.equal(isRedirectTo(redirectError(DENIED), DENIED), true);
  assert.equal(isRedirectTo(redirectError("/login"), DENIED), false);
  assert.equal(isRedirectTo(new Error("Error API: 403"), DENIED), false);
  assert.equal(isRedirectTo(null, DENIED), false);

  assert.equal(findCatalogById([{ catalogo_id: "x", nombre: "X" }], "x").nombre, "X");
  assert.equal(findCatalogById([{ catalogo_id: "x", nombre: "X" }], "y"), null);

  assert.deepEqual(await settle(Promise.resolve(7)), { ok: true, value: 7 });

  const failure = new Error("falla");

  assert.deepEqual(await settle(Promise.reject(failure)), { ok: false, error: failure });
});

// ---------- pantalla ----------

const render = (props) => renderToStaticMarkup(createElement(CatalogUnavailableView, { organizationId: ORG, ...props }));

test("pantalla de catalogo inactivo: encabezado claro, nombre, enlaces para volver y sin datos internos", () => {
  const html = render({ inactiveName: "Ventas 2023" });

  assert.match(html, /<h1[^>]*>Este catálogo está inactivo\.<\/h1>/);
  assert.match(html, /«Ventas 2023» está desactivado/);
  assert.match(html, new RegExp(`href="/organizations/${ORG}/catalogs/inactive"[^>]*>Ver catálogos inactivos`));
  assert.match(html, new RegExp(`href="/organizations/${ORG}"[^>]*>Volver a la organización`));

  // Nada tecnico: ni el id del catalogo, ni tablas, ni detalles del servidor.
  assert.doesNotMatch(html, new RegExp(INACTIVE));
  assert.doesNotMatch(html, /tabla|BigQuery|Error API|404|status/i);
  // Sin estilos en linea (CSP).
  assert.doesNotMatch(html, /\sstyle=/);
  // Los iconos son decorativos.
  assert.match(html, /aria-hidden="true"/);
});

test("pantalla de catalogo inactivo: HTML escapado (el nombre no inyecta marcado)", () => {
  const html = render({ inactiveName: '<img src=x onerror=alert(1)>' });

  assert.doesNotMatch(html, /<img src=x/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
});

test("pantalla de no disponible: mensaje unico, sin nombre ni pistas, un solo camino de vuelta", () => {
  const html = render({});

  assert.match(html, /<h1[^>]*>No se encontró este catálogo\.<\/h1>/);
  assert.match(html, /Puede que ya no exista o que no tengas acceso a él\./);
  assert.match(html, new RegExp(`href="/organizations/${ORG}"[^>]*>Volver a la organización`));
  assert.doesNotMatch(html, /inactivo|Reactivar|catalogs\/inactive/i);
  assert.doesNotMatch(html, new RegExp(INACTIVE));
  assert.doesNotMatch(html, /\sstyle=/);
});

test("la accion de reactivar solo aparece en la pantalla de inactivo (y nunca en la de no disponible)", () => {
  const action = createElement("button", { type: "button" }, "Reactivar");

  assert.match(render({ inactiveName: "Ventas 2023", reactivateAction: action }), /<button type="button">Reactivar<\/button>/);
  assert.doesNotMatch(render({ inactiveName: "Ventas 2023" }), /Reactivar<\/button>/);
  assert.doesNotMatch(render({ reactivateAction: action }), /Reactivar/);
});

test("la reactivacion es la que ya existe (sin ruta ni logica nuevas) y solo para quien administra el catalogo", () => {
  const component = readFileSync(new URL("../src/components/CatalogUnavailable.tsx", import.meta.url), "utf8");

  assert.match(component, /<Can organizationId=\{organizationId\} capability="MANAGE_CATALOG">\s*<ReactivateCatalogButton catalogId=\{catalogId\} \/>\s*<\/Can>/);
  assert.doesNotMatch(component, /fetch\(|authFetch|apiGet|\/reactivate/);
  // El nombre solo se publica en la miga de pan cuando el catalogo esta inactivo y el usuario puede verlo.
  assert.match(component, /inactiveName !== undefined && <BreadcrumbLabel/);
});

// ---------- cobertura de rutas ----------

const CATALOG_SEGMENT = fileURLToPath(new URL("../src/app/organizations/[organizationId]/catalogs/[catalogId]/", import.meta.url));

function pagesUnder(directory) {
  return readdirSync(directory).flatMap((entry) => {
    const full = path.join(directory, entry);

    if (statSync(full).isDirectory()) {
      return pagesUnder(full);
    }

    return entry === "page.tsx" ? [full] : [];
  });
}

test("TODAS las paginas del catalogo (raiz y subrutas) verifican el catalogo con la misma funcion y muestran la misma pantalla", () => {
  const pages = pagesUnder(CATALOG_SEGMENT).map((file) => path.relative(CATALOG_SEGMENT, file).split(path.sep).join("/")).sort();

  // Rutas reales hoy: si aparece una nueva debe sumarse aqui (y usar lookupCatalogSchema).
  assert.deepEqual(pages, [
    "fields/[campoId]/edit/page.tsx",
    "fields/new/page.tsx",
    "fields/page.tsx",
    "import/page.tsx",
    "new/page.tsx",
    "page.tsx",
    "records/[registroId]/edit/page.tsx",
  ]);

  for (const page of pages) {
    const code = readFileSync(path.join(CATALOG_SEGMENT, page), "utf8");

    assert.match(code, /lookupCatalogSchema\(organizationId, catalogId\)/, page);
    assert.match(code, /<CatalogUnavailable\s+organizationId=\{organizationId\}\s+catalogId=\{catalogId\}\s+inactiveName=\{lookup\.status === "inactive" \? lookup\.name : undefined\}\s*\/>/, page);
    // Ninguna pagina vuelve a pedir el esquema directamente (se saltaria la verificacion y caeria en el error generico).
    assert.doesNotMatch(code, /getCatalogSchema\(/, page);
  }
});

test("las lecturas en paralelo no cortan al esquema: el estado de la tabla y el registro se esperan con settle", () => {
  const fields = readFileSync(path.join(CATALOG_SEGMENT, "fields/page.tsx"), "utf8");
  const edit = readFileSync(path.join(CATALOG_SEGMENT, "records/[registroId]/edit/page.tsx"), "utf8");
  const root = readFileSync(path.join(CATALOG_SEGMENT, "page.tsx"), "utf8");

  assert.match(fields, /settle\(getTableStatus\(catalogId\)\)/);
  assert.match(edit, /settle\(\s*getRecord\(/);
  // La pagina del catalogo ya capturaba el error de los registros aparte; sigue igual.
  assert.match(root, /getRecords\(catalogId, \{ limit: RECORDS_PAGE_SIZE \}\)\.then\(/);
});

test("el camino normal no cambia: el servicio solo usa el esquema y la lista de inactivos, y la lista solo se pide tras un 404", () => {
  const service = readFileSync(new URL("../src/services/catalogAvailability.ts", import.meta.url), "utf8");
  const pure = readFileSync(new URL("../src/lib/catalogAvailability.ts", import.meta.url), "utf8");

  assert.match(service, /getSchema: getCatalogSchema/);
  assert.match(service, /getCatalogs\(organization, false\)/);
  // La lectura de inactivos esta DESPUES del bloque que solo relanza lo que no es 404.
  assert.ok(pure.indexOf("getInactiveCatalogs(organizationId)") > pure.indexOf("if (apiErrorStatus(error) !== 404)"));
});

test("sin tocar la seguridad: ni estilos en linea ni cambios de CSP/proxy/backend en el componente y la logica nuevos", () => {
  for (const file of ["../src/components/CatalogUnavailable.tsx", "../src/components/CatalogUnavailableView.tsx", "../src/lib/catalogAvailability.ts", "../src/services/catalogAvailability.ts"]) {
    const code = readFileSync(new URL(file, import.meta.url), "utf8");

    assert.doesNotMatch(code, /style=\{|unsafe-inline|dangerouslySetInnerHTML|localStorage|sessionStorage/, file);
  }
});
