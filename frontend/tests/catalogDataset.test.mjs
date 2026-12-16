// Dataset configurable por catalogo, Paso F-C (frontend): estado de opciones, selector, payload de alta e importacion, errores estables e inmutabilidad (`npm test`).
// Evidencia: UNIT TEST (logica pura y render estatico). La prueba contra el backend DEV real y las respuestas simuladas se documentan en docs/catalog-datasets.md.
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { buildCreateCatalogPayload } from "../src/lib/catalogType.ts";
import {
  CODE_DATASET_INVALID,
  CODE_DATASET_NOT_ALLOWED,
  CODE_DATASET_NOT_AVAILABLE,
  CODE_DATASET_NOT_FOUND,
  MSG_DATASET_ASSIGNED,
  MSG_DATASET_FORBIDDEN,
  MSG_DATASET_LOADING,
  MSG_DATASET_NOT_ALLOWED,
  MSG_DATASET_NOT_AVAILABLE,
  MSG_DATASET_NOT_AVAILABLE_HINT,
  MSG_DATASET_NOT_FOUND,
  appendDataset,
  canSubmitDataset,
  datasetFailure,
  datasetOptionsPath,
  datasetReducer,
  initialDatasetState,
  initialSelection,
  isFixedDataset,
} from "../src/lib/catalogDataset.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const { default: CatalogDatasetSelector } = await loadTsx("@/components/CatalogDatasetSelector");

const ORG = "orgA";
const ok = (datasets, project = "base-maestra-gn") => ({ project, datasets });
const one = ok([{ dataset: "raw_catalogos_dev", is_default: true }]);
const many = ok([
  { dataset: "raw_a", is_default: true },
  { dataset: "raw_b", is_default: false },
  { dataset: "raw_c", is_default: false },
]);
const noDefault = ok([
  { dataset: "raw_a", is_default: false },
  { dataset: "raw_b", is_default: false },
]);

const loaded = (body, status = 200, org = ORG) => datasetReducer(initialDatasetState(org), { type: "loaded", organizationId: org, status, body });
const render = (state, props = {}) => renderToStaticMarkup(createElement(CatalogDatasetSelector, { state, onChange: () => {}, onRetry: () => {}, ...props }));

// --- estado de opciones -------------------------------------------------------------------------------------------------------------

test("el estado inicial es 'cargando' y sin dataset", () => {
  const state = initialDatasetState(ORG);

  assert.equal(state.status, "loading");
  assert.equal(state.selected, null);
  assert.equal(canSubmitDataset(state), false);
});

test("un dataset: se selecciona solo y queda fijo", () => {
  const state = loaded(one);

  assert.equal(state.status, "ready");
  assert.equal(state.selected, "raw_catalogos_dev");
  assert.equal(state.project, "base-maestra-gn");
  assert.equal(isFixedDataset(state), true);
  assert.equal(canSubmitDataset(state), true);
});

test("un solo dataset se selecciona aunque el backend no lo marque como default", () => {
  assert.equal(loaded(ok([{ dataset: "raw_x", is_default: false }])).selected, "raw_x");
});

test("varios datasets: se elige el que el backend marca como default", () => {
  const state = loaded(many);

  assert.equal(state.selected, "raw_a");
  assert.equal(isFixedDataset(state), false);
  assert.deepEqual(state.options.map((option) => option.dataset), ["raw_a", "raw_b", "raw_c"]);
});

test("varios datasets sin default: NO se elige uno arbitrario y no se puede enviar", () => {
  const state = loaded(noDefault);

  assert.equal(state.status, "ready");
  assert.equal(state.selected, null);
  assert.equal(canSubmitDataset(state), false);
});

test("el default no se deduce por nombre", () => {
  assert.equal(initialSelection([{ dataset: "raw_catalogos", is_default: false }, { dataset: "raw_b", is_default: false }]), null);
  assert.equal(initialSelection([{ dataset: "a", is_default: true }, { dataset: "b", is_default: true }]), null, "dos defaults = ambiguo");
});

test("tras un rechazo del servidor no se vuelve a elegir por el usuario cuando hay varios", () => {
  assert.equal(initialSelection(many.datasets, true), null);
  assert.equal(initialSelection(one.datasets, true), "raw_catalogos_dev", "con uno solo no hay nada que elegir");
});

test("el usuario solo puede elegir una opcion cargada (sin entrada libre)", () => {
  let state = loaded(many);

  state = datasetReducer(state, { type: "select", organizationId: ORG, dataset: "raw_b" });
  assert.equal(state.selected, "raw_b");

  for (const forbidden of ["catalog_manager", "raw_zzz", "", "raw_a; DROP", "base-maestra-gn.raw_a"]) {
    const next = datasetReducer(state, { type: "select", organizationId: ORG, dataset: forbidden });

    assert.equal(next.selected, "raw_b", `rechaza ${JSON.stringify(forbidden)}`);
  }
});

test("seleccionar mientras carga o con error no hace nada", () => {
  for (const state of [initialDatasetState(ORG), loaded({}, 500), loaded(null, 403)]) {
    assert.equal(datasetReducer(state, { type: "select", organizationId: ORG, dataset: "raw_a" }).selected, null);
  }
});

test("error al cargar: sin fallback del cliente y sin enviar", () => {
  for (const [status, body] of [[500, null], [404, { detail: "x" }], [200, null], [200, {}], [200, { project: "p", datasets: "no" }], [200, { project: "", datasets: [] }], [200, ok([{ dataset: 5 }])]]) {
    const state = loaded(body, status);

    assert.equal(state.status, "error", JSON.stringify([status, body]));
    assert.equal(state.selected, null);
    assert.equal(canSubmitDataset(state), false);
  }

  assert.equal(datasetReducer(initialDatasetState(ORG), { type: "failed", organizationId: ORG }).status, "error");
});

test("sin permiso (403): mensaje claro, sin datasets parciales ni fallback", () => {
  const state = loaded({ detail: "No autorizado" }, 403);

  assert.equal(state.status, "forbidden");
  assert.equal(state.message, MSG_DATASET_FORBIDDEN);
  assert.deepEqual(state.options, []);
  assert.equal(canSubmitDataset(state), false);
});

test("sin opciones: CATALOG_DATASET_NOT_AVAILABLE (409) o lista vacia = estado especifico", () => {
  for (const state of [
    loaded({ detail: { code: CODE_DATASET_NOT_AVAILABLE, message: "x" } }, 409),
    loaded(ok([])),
  ]) {
    assert.equal(state.status, "empty");
    assert.equal(state.message, MSG_DATASET_NOT_AVAILABLE);
    assert.equal(canSubmitDataset(state), false);
  }
});

test("cambio de organizacion: se limpia el dataset anterior y una respuesta tardia se ignora", () => {
  let state = loaded(many);

  state = datasetReducer(state, { type: "select", organizationId: ORG, dataset: "raw_c" });
  assert.equal(state.selected, "raw_c");

  state = datasetReducer(state, { type: "load", organizationId: "orgB" });
  assert.equal(state.organizationId, "orgB");
  assert.equal(state.status, "loading");
  assert.equal(state.selected, null, "no se conserva el dataset de otra organizacion");
  assert.equal(canSubmitDataset(state), false, "no se puede enviar durante la transicion");

  const late = datasetReducer(state, { type: "loaded", organizationId: ORG, status: 200, body: many });

  assert.equal(late, state, "la respuesta de la organizacion anterior se ignora");
  assert.equal(datasetReducer(state, { type: "select", organizationId: ORG, dataset: "raw_a" }), state);

  const next = datasetReducer(state, { type: "loaded", organizationId: "orgB", status: 200, body: one });

  assert.equal(next.selected, "raw_catalogos_dev");
});

test("el proyecto sale de la respuesta del backend", () => {
  assert.equal(loaded(ok(one.datasets, "otro-proyecto")).project, "otro-proyecto");
});

test("la peticion es por organizacion y no hay cache ni listado global", () => {
  assert.equal(datasetOptionsPath("orgA"), "/organizations/orgA/catalog-datasets");
  assert.equal(datasetOptionsPath("a/b"), "/organizations/a%2Fb/catalog-datasets");

  const hook = source("lib/useCatalogDatasets.ts");

  assert.match(hook, /datasetOptionsPath\(organizationId\)/);
  assert.doesNotMatch(hook, /localStorage|sessionStorage|new Map|cache\./i);
  assert.doesNotMatch(hook, /list_datasets|raw_catalogos/);
});

// --- errores estables ---------------------------------------------------------------------------------------------------------------

test("errores del servidor se mapean por CODIGO", () => {
  const notAllowed = datasetFailure({ detail: { code: CODE_DATASET_NOT_ALLOWED, message: "texto cualquiera" } });

  assert.deepEqual(
    [notAllowed.message, notAllowed.reload, notAllowed.atSelector],
    [MSG_DATASET_NOT_ALLOWED, true, true],
  );

  const notFound = datasetFailure({ detail: { code: CODE_DATASET_NOT_FOUND, message: "otro" } });

  assert.deepEqual([notFound.message, notFound.reload], [MSG_DATASET_NOT_FOUND, true]);

  const notAvailable = datasetFailure({ detail: { code: CODE_DATASET_NOT_AVAILABLE, message: "x" } });

  assert.equal(notAvailable.message, MSG_DATASET_NOT_AVAILABLE);

  const invalid = datasetFailure({ detail: { code: CODE_DATASET_INVALID, message: "x" } });

  assert.deepEqual([invalid.atSelector, invalid.reload], [false, false], "error general de configuracion: no se intenta corregir");
});

test("lo que no es de dataset no se captura", () => {
  for (const body of [null, {}, { detail: "texto" }, { detail: { code: "FOLDER_REQUIRED", message: "x" } }, { detail: [] }, "x"]) {
    assert.equal(datasetFailure(body), null, JSON.stringify(body));
  }
});

test("el mensaje del servidor no se usa para decidir", () => {
  assert.equal(datasetFailure({ detail: { code: "OTRO", message: MSG_DATASET_NOT_ALLOWED } }), null);
});

// --- payloads -----------------------------------------------------------------------------------------------------------------------

const base = { organizationId: ORG, nombre: "N", descripcion: "", tablaBigquery: "t", permiteImagenes: false, campoNombreImagen: null, carpetaImagenes: "" };

test("POST /catalogs envia dataset_bigquery y nunca el proyecto (Normal y Objetivos)", () => {
  for (const type of ["normal", "objetivos"]) {
    const payload = buildCreateCatalogPayload({ ...base, type, datasetBigquery: "raw_b" });

    assert.equal(payload.dataset_bigquery, "raw_b");
    assert.equal(payload.tipo_catalogo, type);

    for (const key of Object.keys(payload)) {
      assert.doesNotMatch(key, /proyecto|project/i, `no se envia ${key}`);
    }
  }
});

test("el dataset no cambia las reglas de imagenes", () => {
  const objectives = buildCreateCatalogPayload({ ...base, type: "objetivos", permiteImagenes: true, campoNombreImagen: "X", carpetaImagenes: "F", datasetBigquery: "raw_a" });

  assert.equal(objectives.permite_imagenes, false);
  assert.equal("carpeta_imagenes" in objectives, false);

  const normal = buildCreateCatalogPayload({ ...base, type: "normal", permiteImagenes: true, campoNombreImagen: "X", carpetaImagenes: "F", datasetBigquery: "raw_a" });

  assert.equal(normal.permite_imagenes, true);
  assert.equal(normal.carpeta_imagenes, "F");
});

test("sin dataset elegido el payload anterior no cambia (compatibilidad)", () => {
  assert.equal("dataset_bigquery" in buildCreateCatalogPayload({ ...base, type: "normal" }), false);
});

test("import-file envia dataset_bigquery en el FormData y nunca el proyecto", () => {
  const form = new FormData();

  appendDataset(form, "raw_a");
  assert.equal(form.get("dataset_bigquery"), "raw_a");
  assert.deepEqual([...form.keys()], ["dataset_bigquery"]);

  const empty = new FormData();

  appendDataset(empty, null);
  assert.deepEqual([...empty.keys()], []);
});

// --- formulario ---------------------------------------------------------------------------------------------------------------------

test("NewCatalogForm: dataset desde las opciones, bloqueo del envio, recarga tras un rechazo y tipo Normal al importar", () => {
  const form = source("components/NewCatalogForm.tsx");

  assert.match(form, /useCatalogDatasets\(organizationId\)/);
  assert.match(form, /<CatalogDatasetSelector/);
  assert.match(form, /datasetBigquery: datasets\.state\.selected/);
  assert.match(form, /appendDataset\(uploadData, datasets\.state\.selected\)/);
  assert.match(form, /!datasetReady/, "el boton se bloquea sin un dataset valido");
  assert.match(form, /if \(!datasetReady \|\| !fieldProblems\.validate\(\)\) \{\s*return;/, "el submit tambien se protege");
  assert.match(form, /datasets\.reload\(true\)/, "tras NOT_ALLOWED / NOT_FOUND se recargan las opciones");
  assert.match(form, /setCatalogType\("normal"\)/, "al adjuntar un archivo el tipo vuelve a Normal");
  assert.doesNotMatch(form, /proyecto_bigquery|raw_catalogos|"base-maestra/, "ningun proyecto ni dataset fijo en el formulario");
  assert.doesNotMatch(form, /uploadData\.append\(\s*"(tipo_catalogo|proyecto)/);
});

test("el rechazo del dataset no se reintenta solo ni elige otro en silencio", () => {
  const form = source("components/NewCatalogForm.tsx");
  const handler = form.slice(form.indexOf("function handleDatasetFailure"), form.indexOf("function handleTypeChange"));

  assert.doesNotMatch(handler, /handleSubmit|authFetch|setTimeout|datasets\.select/);
});

// --- selector (render estatico) -----------------------------------------------------------------------------------------------------

test("selector cargando: loader institucional con mensaje accesible", () => {
  const html = render(initialDatasetState(ORG));

  assert.match(html, /role="status"/);
  assert.match(html, new RegExp(MSG_DATASET_LOADING.replace(/\./g, "\\.")));
  assert.doesNotMatch(html, /<select/);
});

test("selector con un dataset: proyecto de solo lectura, dataset fijo y deshabilitado", () => {
  const html = render(loaded(one));

  assert.match(html, /<input[^>]*id="dataset_project"[^>]*readOnly=""|<input[^>]*readonly=""[^>]*id="dataset_project"|<input[^>]*id="dataset_project"[^>]*readonly/i);
  assert.match(html, /value="base-maestra-gn"/);
  assert.match(html, /<select[^>]*\sdisabled=""/);
  assert.match(html, /raw_catalogos_dev/);
  assert.match(html, new RegExp(MSG_DATASET_ASSIGNED));
  assert.doesNotMatch(html, /Selecciona un dataset/);
  assert.doesNotMatch(html, /<input[^>]*id="dataset_project"[^>]*name=/, "el proyecto no es un campo del formulario");
});

test("selector con varios: lista las opciones, selecciona el default y se puede cambiar", () => {
  const html = render(loaded(many));

  assert.match(html, /<option value="raw_a" selected/);
  assert.match(html, /<option value="raw_b"/);
  assert.match(html, /<option value="raw_c"/);
  assert.doesNotMatch(html, /<select[^>]*\sdisabled=""/);
});

test("selector con varios sin default: estado claro y sin seleccion arbitraria", () => {
  const html = render(loaded(noDefault));

  assert.match(html, /Selecciona un dataset/);
  assert.match(html, /Selecciona el dataset donde se creará la tabla/);
  assert.doesNotMatch(html, /<option value="raw_a" selected/);
});

test("selector deshabilitado mientras se guarda", () => {
  assert.match(render(loaded(many), { disabled: true }), /<select[^>]*\sdisabled=""/);
});

test("selector con error de carga: alerta y Reintentar", () => {
  const html = render(loaded(null, 500));

  assert.match(html, /role="alert"/);
  assert.match(html, /No se pudieron cargar los destinos disponibles/);
  assert.match(html, /Reintentar/);
  assert.doesNotMatch(html, /<select/);
});

test("selector sin permiso: mensaje y sin Reintentar", () => {
  const html = render(loaded({ detail: "x" }, 403));

  assert.match(html, new RegExp(MSG_DATASET_FORBIDDEN));
  assert.doesNotMatch(html, /Reintentar/);
});

test("selector sin opciones: mensaje especifico, no un fallo generico", () => {
  const html = render(loaded({ detail: { code: CODE_DATASET_NOT_AVAILABLE, message: "x" } }, 409));

  assert.match(html, new RegExp(MSG_DATASET_NOT_AVAILABLE));
  assert.match(html, new RegExp(MSG_DATASET_NOT_AVAILABLE_HINT));
  assert.doesNotMatch(html, /No se pudieron cargar/);
});

test("rechazo del servidor: error asociado al selector, con icono y texto", () => {
  const html = render(loaded(many), { error: MSG_DATASET_NOT_ALLOWED });

  assert.match(html, /id="dataset_bigquery_error"/);
  assert.match(html, /aria-describedby="dataset_bigquery_error"/);
  assert.match(html, /aria-invalid="true"/);
  assert.match(html, new RegExp(MSG_DATASET_NOT_ALLOWED));
});

test("accesibilidad: etiquetas asociadas y sin ancho fijo que cause scroll horizontal", () => {
  const html = render(loaded(many));

  assert.match(html, /<label[^>]*for="dataset_bigquery"/);
  assert.match(html, /<label[^>]*for="dataset_project"/);

  const component = source("components/CatalogDatasetSelector.tsx");

  assert.doesNotMatch(component, /\bw-\[\d+px\]|min-w-\[|\bwidth:\s*\d/);
  assert.match(source("components/ui/Alert.tsx"), /flex-wrap/);                    // el aviso de error (Alert) acomoda sus acciones sin desbordar
  assert.doesNotMatch(component, /#[0-9a-fA-F]{3,8}\b|rgb\(/, "solo tokens del sistema de diseno");
});

// --- inmutabilidad ------------------------------------------------------------------------------------------------------------------

test("el dataset es inmutable: el selector solo existe en el alta; ninguna edicion lo ofrece", () => {
  const dir = new URL("../src/", import.meta.url);
  const files = [];

  (function walk(path) {
    for (const entry of readdirSync(path, { withFileTypes: true })) {
      const full = new URL(entry.name + (entry.isDirectory() ? "/" : ""), path);

      if (entry.isDirectory()) {
        walk(full);
      } else if (/\.(tsx?|mjs)$/.test(entry.name)) {
        files.push(full);
      }
    }
  })(dir);

  const users = files.filter((file) => /CatalogDatasetSelector|useCatalogDatasets/.test(read(file)) && !/CatalogDatasetSelector\.tsx$|useCatalogDatasets\.ts$/.test(file.pathname));

  assert.deepEqual(users.map((file) => file.pathname.split("/").pop()), ["NewCatalogForm.tsx"]);

  for (const edit of ["EditCatalogFieldForm.tsx", "NewCatalogFieldForm.tsx", "CatalogFieldEditor.tsx", "OrganizationForm.tsx"]) {
    assert.doesNotMatch(source(`components/${edit}`), /dataset_bigquery/, `${edit} no ofrece dataset`);
  }

  for (const file of files) {
    if (/\/app\//.test(file.pathname) && /catalogs\/\[catalogId\]/.test(file.pathname)) {
      assert.doesNotMatch(read(file), /method:\s*"(PUT|PATCH)"[\s\S]{0,200}dataset_bigquery/, file.pathname);
    }
  }
});
