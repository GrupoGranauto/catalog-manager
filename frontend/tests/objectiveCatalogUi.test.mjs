// Soporte para catalogos normales y de objetivos, Paso D (frontend): selector Normal | Objetivos, indicador de campos minimos, proteccion dinamica, edicion de tipo y errores estables
// (`npm test`). La regla vive en el backend (objective_integrity.py); aqui se prueba la guia de la interfaz y el manejo de los codigos estables.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  CATALOG_TYPES,
  CATALOG_TYPE_HELP,
  CATALOG_TYPE_LABELS,
  DEFAULT_CATALOG_TYPE,
  MSG_IMPORT_ONLY_NORMAL,
  MSG_OBJECTIVES_NO_IMAGES,
  buildCreateCatalogPayload,
  catalogTypeOf,
  effectiveCreationType,
  imagesAllowed,
  isObjectivesCatalog,
} from "../src/lib/catalogType.ts";
import {
  CODE_OBJECTIVE_REQUIRED_FIELD,
  CODE_OBJECTIVE_REQUIREMENTS_UNMET,
  MSG_OBJECTIVE_UNMET,
  objectiveRequiredMessage,
  parseStructureFailure,
  requiredTypeName,
} from "../src/lib/structureErrors.ts";
import { loadTsx } from "./helpers/loadTsx.mjs";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const { blockedTypeChanges, evaluateRequirements, lostRequirement, satisfiedType, uniqueRequiredFields, withDrafts } = await loadTsx("@/lib/objectiveRequirements");
const { combinedFieldProtection, objectiveProtectionMessage } = await loadTsx("@/lib/objectiveProtection");
const { submitFieldDelete, submitFieldEdit } = await loadTsx("@/lib/fieldEdit");
const { default: ObjectiveRequirementsStatus } = await loadTsx("@/components/ui/ObjectiveRequirementsStatus");
const { default: CatalogTypeBadge } = await loadTsx("@/components/ui/CatalogTypeBadge");
const { FieldProtectionBadge, FieldProtectionNotice } = await loadTsx("@/components/ui/FieldProtection");

const html = (element) => renderToStaticMarkup(element);
const f = (campo_id, tipo, extra = {}) => ({ campo_id, nombre_campo: campo_id.toUpperCase(), tipo, activo: true, calculado: false, ...extra });
const minimum = () => [f("s", "STRING"), f("d", "DATE"), f("n", "NUMERIC")];

// --- tipo de catalogo y creacion ----------------------------------------------------------------------------------------------------

test("el tipo por omision es Normal y solo existen Normal y Objetivos", () => {
  assert.equal(DEFAULT_CATALOG_TYPE, "normal");
  assert.deepEqual([...CATALOG_TYPES], ["normal", "objetivos"]);
  assert.deepEqual(CATALOG_TYPE_LABELS, { normal: "Normal", objetivos: "Objetivos" });
  assert.match(CATALOG_TYPE_HELP.normal, /sin requisitos estructurales mínimos/);
  assert.match(CATALOG_TYPE_HELP.objetivos, /Texto.*Fecha.*Decimal/, "nombres amigables, no tipos de BigQuery");
  assert.doesNotMatch(CATALOG_TYPE_HELP.objetivos, /STRING|DATE|NUMERIC/);
});

test("el tipo efectivo de un catalogo: metadata anterior o desconocida es normal", () => {
  for (const catalog of [null, undefined, {}, { tipo_catalogo: null }, { tipo_catalogo: "" }, { tipo_catalogo: "otro" }, { tipo_catalogo: "normal" }]) {
    assert.equal(catalogTypeOf(catalog), "normal");
    assert.equal(isObjectivesCatalog(catalog), false);
  }

  assert.equal(catalogTypeOf({ tipo_catalogo: "objetivos" }), "objetivos");
  assert.equal(catalogTypeOf({ tipo_catalogo: " Objetivos " }), "objetivos");
  assert.equal(isObjectivesCatalog({ tipo_catalogo: "objetivos" }), true);
});

const baseInput = { organizationId: "orgA", nombre: "N", descripcion: "d", tablaBigquery: "t", permiteImagenes: false, campoNombreImagen: null, carpetaImagenes: "" };

test("el payload de creacion lleva siempre tipo_catalogo (normal por omision) y un objetivos nunca lleva imagenes", () => {
  assert.deepEqual(buildCreateCatalogPayload({ ...baseInput, type: "normal" }), {
    organizacion_id: "orgA", nombre: "N", descripcion: "d", tabla_bigquery: "t", tipo_catalogo: "normal", permite_imagenes: false, campo_nombre_imagen: null,
  });

  const objectives = buildCreateCatalogPayload({ ...baseInput, type: "objetivos", permiteImagenes: true, campoNombreImagen: "IMG", carpetaImagenes: "Obj" });

  assert.equal(objectives.tipo_catalogo, "objetivos");
  assert.equal(objectives.permite_imagenes, false);
  assert.equal(objectives.campo_nombre_imagen, null);
  assert.ok(!("carpeta_imagenes" in objectives));
  assert.ok(!("campos" in objectives) && !("fields" in objectives), "un catalogo de objetivos se crea VACIO: sin campos automaticos");

  const normalWithImages = buildCreateCatalogPayload({ ...baseInput, type: "normal", permiteImagenes: true, campoNombreImagen: "IMG", carpetaImagenes: "Gerentes" });

  assert.equal(normalWithImages.permite_imagenes, true);
  assert.equal(normalWithImages.carpeta_imagenes, "Gerentes");
  assert.equal(normalWithImages.campo_nombre_imagen, "IMG");
});

test("crear desde archivo es siempre Normal y los objetivos no admiten imagenes", () => {
  assert.equal(effectiveCreationType("objetivos", true), "normal");
  assert.equal(effectiveCreationType("objetivos", false), "objetivos");
  assert.equal(effectiveCreationType("normal", true), "normal");
  assert.equal(imagesAllowed("objetivos"), false);
  assert.equal(imagesAllowed("normal"), true);
  assert.match(MSG_IMPORT_ONLY_NORMAL, /normal/);
  assert.equal(MSG_OBJECTIVES_NO_IMAGES, "Los catálogos de objetivos no admiten imágenes.");
});

test("NewCatalogForm: reutiliza SegmentedControl, Normal por omision, apaga las imagenes y la importacion queda en Normal", () => {
  const form = source("components/NewCatalogForm.tsx");

  assert.match(form, /import SegmentedControl from "@\/components\/ui\/SegmentedControl"/);
  assert.match(form, /useState<CatalogType>\("normal"\)/);
  assert.match(form, /options=\{CATALOG_TYPES\.map\(/);
  assert.match(form, /value=\{effectiveType\}/);
  assert.match(form, /disabled=\{saving \|\| hasFile\}/, "con un archivo el selector queda bloqueado en Normal");
  assert.match(form, /const effectiveType = effectiveCreationType\(catalogType, hasFile\);/);
  assert.match(form, /setCatalogType\("normal"\);\s*setHasFile\(true\);/, "adjuntar un archivo devuelve el tipo a Normal");
  assert.match(form, /if \(!imagesAllowed\(next\)\) \{\s*setPermiteImagenes\(false\);\s*setCarpetaImagenes\(""\);/, "cambiar a Objetivos apaga y limpia las imagenes");
  assert.match(form, /checked=\{allowImages && permiteImagenes\}\s*disabled=\{!allowImages\}/);
  assert.match(form, /MSG_OBJECTIVES_NO_IMAGES/);
  assert.match(form, /MSG_IMPORT_ONLY_NORMAL/);
  assert.match(form, /type: effectiveType,/);

  // la importacion no envia ningun tipo (el backend rechazaria objetivos)
  const importPart = form.slice(form.indexOf("const uploadData = new FormData();", form.indexOf("handleSubmit")), form.indexOf("const response = await authFetch(`${API_URL}/catalogs/import-file`"));

  assert.doesNotMatch(importPart, /tipo_catalogo/);
  assert.doesNotMatch(form, /ruta_imagenes|public_html/);
});

test("el tipo no se puede cambiar despues: ningun selector fuera de la creacion, solo una insignia informativa", () => {
  const users = ["components/EditCatalogFieldForm.tsx", "components/NewCatalogFieldForm.tsx", "components/CatalogFieldsTable.tsx", "components/CatalogFieldList.tsx"];

  for (const file of users) {
    assert.doesNotMatch(source(file), /CATALOG_TYPES|CATALOG_TYPE_LABELS|SegmentedControl<CatalogType>/, file);
  }

  const badge = source("components/ui/CatalogTypeBadge.tsx");

  assert.doesNotMatch(badge, /<button|<select|<input|onClick|onChange/);
  assert.match(html(createElement(CatalogTypeBadge, { catalog: { tipo_catalogo: "objetivos" } })), />Objetivos</);
  assert.match(html(createElement(CatalogTypeBadge, { catalog: null })), />Normal</);
  assert.match(html(createElement(CatalogTypeBadge, { catalog: {} })), /data-catalog-type="normal"/);

  for (const page of ["fields/page.tsx", "fields/new/page.tsx", "fields/[campoId]/edit/page.tsx"]) {
    assert.match(source(`app/organizations/[organizationId]/catalogs/[catalogId]/${page}`), /<CatalogTypeBadge catalog=\{schema\.catalog\} \/>/, page);
  }
});

// --- indicador de requisitos ----------------------------------------------------------------------------------------------------------

const missing = (fields) => evaluateRequirements(fields).missing;

test("indicador: vacio falta todo; cada tipo que se agrega cumple su requisito", () => {
  assert.deepEqual(missing([]), ["STRING", "DATE", "NUMERIC"]);
  assert.deepEqual(missing([f("s", "STRING")]), ["DATE", "NUMERIC"]);
  assert.deepEqual(missing([f("s", "STRING"), f("d", "DATE")]), ["NUMERIC"]);
  assert.deepEqual(missing(minimum()), []);
  assert.equal(evaluateRequirements(minimum()).isValid, true);
  assert.equal(evaluateRequirements([]).isValid, false);
});

test("indicador: un NUMERIC calculado, INT64, otros tipos e inactivos no cuentan; nombres y obligatorio tampoco importan", () => {
  assert.deepEqual(missing([f("s", "STRING"), f("d", "DATE"), f("n", "NUMERIC", { calculado: true })]), ["NUMERIC"]);
  assert.deepEqual(missing([f("s", "STRING"), f("d", "DATE"), f("n", "NUMERIC", { calculado: false, calculo: { v: 1 } })]), ["NUMERIC"], "una formula marca el campo como calculado");
  assert.deepEqual(missing([f("s", "STRING"), f("d", "DATE"), f("i", "INT64")]), ["NUMERIC"]);

  for (const kind of ["FLOAT64", "BOOL", "DATETIME", "TIMESTAMP", "IMAGEN"]) {
    assert.deepEqual(missing([f("x", kind)]), ["STRING", "DATE", "NUMERIC"], kind);
  }

  assert.deepEqual(missing([f("s", "STRING"), f("d", "DATE"), f("n", "NUMERIC", { activo: false })]), ["NUMERIC"]);
  assert.deepEqual(missing([f("AGENCIA", "STRING"), f("MES", "DATE", { obligatorio: false }), f("OBJETIVO", "NUMERIC", { obligatorio: true })]), []);
  assert.deepEqual(missing([f("SUCURSAL", "STRING"), f("FECHA_OBJ", "DATE"), f("META", "NUMERIC")]), []);
  assert.equal(satisfiedType({ tipo: "date", activo: true }), "DATE");
  assert.equal(satisfiedType({ tipo: "DATE", obligatorio: true, activo: true }), "DATE", "Obligatorio no es un requisito de objetivos");
});

test("indicador: items con etiquetas amigables (Texto, Fecha, Decimal) y estado por requisito", () => {
  const result = evaluateRequirements([f("s", "STRING"), f("d", "DATE")]);

  assert.deepEqual(result.items.map((item) => [item.label, item.met]), [["Texto", true], ["Fecha", true], ["Decimal", false]]);
});

test("el indicador se dibuja con icono y texto (no solo color): estados 'listo' y 'falta' y lo que falta", () => {
  const markup = html(createElement(ObjectiveRequirementsStatus, { fields: [f("s", "STRING"), f("d", "DATE")] }));

  assert.match(markup, /aria-label="Campos mínimos de objetivos"/);
  assert.match(markup, /aria-live="polite"/);
  assert.match(markup, /Campos mínimos de objetivos/);
  assert.match(markup, /data-requirement="STRING" data-met="true"[^>]*>.*?Texto.*?· listo/s);
  assert.match(markup, /data-requirement="NUMERIC" data-met="false"[^>]*>.*?Decimal.*?· falta/s);
  assert.match(markup, /Falta: Decimal/);
  assert.equal((markup.match(/aria-hidden="true"/g) ?? []).length, 3, "los iconos son decorativos: el estado lo da el texto");
  assert.doesNotMatch(markup, /STRING<|DATE<|NUMERIC<|>Entero|INT64/, "sin tipos de BigQuery como texto principal");

  const complete = html(createElement(ObjectiveRequirementsStatus, { fields: minimum() }));

  assert.match(complete, /Estructura mínima completa/);
  assert.doesNotMatch(complete, /· falta|Falta:/);
});

test("el indicador es responsive: se apila con flex-wrap, sin anchos fijos ni scroll horizontal", () => {
  const code = source("components/ui/ObjectiveRequirementsStatus.tsx");

  assert.match(code, /flex flex-wrap/);
  assert.doesNotMatch(code, /overflow-x|whitespace-nowrap|w-\[|min-w-/);
  assert.match(code, /border-line bg-surface/);
  assert.match(code, /strokeWidth=\{1\.75\}/);
});

test("el constructor: existentes + borradores en vivo; agregar, cambiar tipo y normal/calculado actualizan; reordenar no cambia nada", () => {
  const existing = [f("e-s", "STRING")];
  const row = (id, tipo, extra = {}) => ({ id, kind: "normal", tipo, status: "idle", nombre_campo: `CAMPO_${id}`, ...extra });

  assert.deepEqual(missing(withDrafts(existing, [row(1, "STRING")])), ["DATE", "NUMERIC"]);
  assert.deepEqual(missing(withDrafts(existing, [row(1, "DATE"), row(2, "NUMERIC")])), []);
  assert.deepEqual(missing(withDrafts(existing, [row(1, "DATE"), row(2, "NUMERIC", { kind: "calculated" })])), ["NUMERIC"], "un borrador calculado no cuenta");
  assert.deepEqual(missing(withDrafts(existing, [row(1, "DATE"), row(2, "INT64")])), ["NUMERIC"]);

  const rows = [row(1, "DATE"), row(2, "NUMERIC"), row(3, "BOOL")];

  assert.deepEqual(evaluateRequirements(withDrafts(existing, rows)), evaluateRequirements(withDrafts(existing, [...rows].reverse())));
  assert.deepEqual(missing(withDrafts(existing, [row(1, "DATE", { status: "done", campoId: "e-s" })])), ["DATE", "NUMERIC"], "un borrador creado que ya llego en `fields` no se cuenta dos veces");
  assert.equal(evaluateRequirements(withDrafts(existing, [row(1, "DATE", { status: "done", campoId: "e-s" })])).counts.STRING, 1);
  assert.deepEqual(missing(withDrafts(existing, [row(1, "DATE", { nombre_campo: "  " }), row(2, "NUMERIC", { nombre_campo: "" })])), ["DATE", "NUMERIC"], "un borrador sin nombre (el espacio en blanco del constructor) no cuenta");
});

test("NewCatalogFieldForm muestra el indicador solo en objetivos y no bloquea guardar un lote incompleto", () => {
  const form = source("components/NewCatalogFieldForm.tsx");

  assert.match(form, /isObjectivesCatalog\(\{ tipo_catalogo: catalogType \}\) && <ObjectiveRequirementsStatus fields=\{withDrafts\(fields, rows\)\} \/>/);
  assert.doesNotMatch(form, /isValid|evaluateRequirements|OBJECTIVE_REQ/, "el lote no se bloquea por estar incompleto (D3: construccion incremental)");
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/new/page.tsx"), /catalogType=\{schema\.catalog\.tipo_catalogo\}/);
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx"), /isObjectivesCatalog\(schema\.catalog\) && <ObjectiveRequirementsStatus fields=\{fields\} \/>/);
});

// --- proteccion dinamica ---------------------------------------------------------------------------------------------------------------

const objectives = { tipo_catalogo: "objetivos" };

test("proteccion: el unico STRING, DATE o NUMERIC esta protegido y dos del mismo tipo no", () => {
  assert.deepEqual([...uniqueRequiredFields(minimum())], [["s", "STRING"], ["d", "DATE"], ["n", "NUMERIC"]]);

  for (const kind of ["STRING", "DATE", "NUMERIC"]) {
    const fields = [...minimum(), f("extra", kind)];

    assert.ok(![...uniqueRequiredFields(fields).values()].includes(kind), `con dos ${kind} ninguno es unico`);
  }
});

test("proteccion dinamica: al eliminar uno de dos DATE el restante pasa a estar protegido; no hay bandera permanente", () => {
  const two = [f("s", "STRING"), f("A", "DATE"), f("B", "DATE"), f("n", "NUMERIC")];

  assert.equal(combinedFieldProtection(objectives, two, two[1]), null);
  assert.equal(combinedFieldProtection(objectives, two, two[2]), null);

  const afterA = two.filter((field) => field.campo_id !== "A");
  const protection = combinedFieldProtection(objectives, afterA, afterA[1]);

  assert.equal(protection.reason, "objective_required_field");
  assert.equal(protection.requiredType, "DATE");
  assert.equal(protection.message, "Es el único campo Fecha requerido por un catálogo de objetivos.");
  assert.equal(protection.message, objectiveProtectionMessage("DATE"));
});

test("proteccion: calculados, inactivos y otros tipos no satisfacen ni se protegen", () => {
  const fields = [...minimum(), f("c", "NUMERIC", { calculado: true }), f("old", "DATE", { activo: false }), f("b", "BOOL")];

  assert.equal(combinedFieldProtection(objectives, fields, fields[3]), null, "el calculado no esta protegido");
  assert.equal(combinedFieldProtection(objectives, fields, fields[5]), null, "BOOL no esta protegido");
  assert.equal(combinedFieldProtection(objectives, fields, fields[2]).requiredType, "NUMERIC", "el NUMERIC normal sigue siendo el unico: el calculado no lo libera");
  assert.equal(combinedFieldProtection(objectives, fields, fields[1]).requiredType, "DATE", "el DATE inactivo no lo libera");
});

test("proteccion: un catalogo normal no se protege por tipo; la proteccion de imagenes sigue funcionando", () => {
  const fields = minimum();

  assert.equal(combinedFieldProtection({ tipo_catalogo: "normal" }, fields, fields[1]), null);
  assert.equal(combinedFieldProtection(null, fields, fields[1]), null);
  assert.equal(combinedFieldProtection({}, fields, fields[1]), null);

  const withImage = [...fields, f("img", "IMAGEN", { nombre_campo: "FOTO" })];
  const image = combinedFieldProtection({ permite_imagenes: true, campo_nombre_imagen: null }, withImage, withImage[3]);

  assert.equal(image.reason, "image_field_required");
  assert.equal(image.requiredType, "IMAGEN");
  assert.match(image.message, /único campo de imagen/);
});

test("proteccion: se reutiliza FieldProtection (candado, Protegido, motivo y tipo requerido) sin un sistema visual paralelo", () => {
  const protection = combinedFieldProtection(objectives, minimum(), minimum()[1]);
  const badge = html(createElement(FieldProtectionBadge, { protection }));
  const notice = html(createElement(FieldProtectionNotice, { protection }));

  assert.match(badge, /Protegido/);
  assert.match(badge, /Es el único campo Fecha requerido por un catálogo de objetivos\./);
  assert.match(notice, /Campo protegido: no se puede eliminar\./);
  assert.match(notice, /Tipo requerido: Fecha \(DATE\)\./);
  assert.match(notice, /Tampoco se puede cambiar a un tipo que deje sin cumplir ese requisito\./);
  assert.doesNotMatch(html(createElement(FieldProtectionNotice, { protection: { reason: "image_field_required", message: "x", requiredType: "IMAGEN" } })), /Tampoco se puede cambiar/);
  assert.match(source("components/CatalogFieldsTable.tsx"), /\{!field\.protection && \(\s*<RowActionButtons[\s\S]*?<DeleteCatalogFieldButton/, "un campo protegido no ofrece Eliminar");
});

// --- edicion de tipo --------------------------------------------------------------------------------------------------------------------

const ALL = ["STRING", "INT64", "NUMERIC", "BOOL", "DATE", "DATETIME", "TIMESTAMP", "IMAGEN"];

test("edicion: el unico DATE solo puede quedar como DATE; con dos DATE se puede cambiar uno", () => {
  const blocked = blockedTypeChanges(minimum(), "d", ALL);

  assert.deepEqual([...blocked.keys()].sort(), ALL.filter((type) => type !== "DATE").sort());
  assert.ok([...blocked.values()].every((kind) => kind === "DATE"));
  assert.equal(blocked.has("DATE"), false, "el tipo actual sigue siendo valido");

  assert.equal(blockedTypeChanges([...minimum(), f("d2", "DATE")], "d", ALL).size, 0);
  assert.equal(blockedTypeChanges([...minimum(), f("d2", "DATE")], "d2", ALL).size, 0);
});

test("edicion: un campo que no es el unico requerido, un irrelevante y un calculado no se bloquean", () => {
  assert.equal(blockedTypeChanges([...minimum(), f("b", "BOOL")], "b", ALL).size, 0);
  assert.equal(blockedTypeChanges([...minimum(), f("c", "NUMERIC", { calculado: true })], "c", ALL).size, 0);
  assert.equal(blockedTypeChanges(minimum(), "n", ALL).has("INT64"), true, "NUMERIC unico -> INT64 deja Decimal sin cumplir");
});

test("edicion: no empeorar; un requisito que ya faltaba no bloquea y un cambio que repara es valido", () => {
  const incomplete = [f("s", "STRING"), f("b", "BOOL")];                 // faltan DATE y NUMERIC

  assert.equal(lostRequirement(incomplete, "b", "TIMESTAMP"), null);
  assert.equal(lostRequirement(incomplete, "s", "DATE"), "STRING");
  assert.equal(lostRequirement([f("s", "STRING"), f("d", "DATE"), f("i", "INT64")], "i", "NUMERIC"), null, "completa un requisito faltante");
  assert.equal(lostRequirement(minimum(), "d", null), "DATE", "eliminar el unico DATE");
  assert.equal(lostRequirement([...minimum(), f("d2", "DATE")], "d", null), null);
});

test("EditCatalogFieldForm: opciones de tipo deshabilitadas con explicacion; etiqueta y obligatorio siguen igual", () => {
  const form = source("components/EditCatalogFieldForm.tsx");

  assert.match(form, /isObjectivesCatalog\(\{ tipo_catalogo: catalogType \}\) && !isCalculated \? blockedTypeChanges\(fields, field\.campo_id, FIELD_TYPES\)/);
  assert.match(form, /<option key=\{type\} value=\{type\} disabled=\{blockedTypes\.has\(type\)\}>/);
  assert.match(form, /no disponible/);
  assert.match(form, /Es el único campo \$\{requiredTypeName\(requiredHere\)\} requerido por el catálogo de objetivos/);
  assert.match(source("app/organizations/[organizationId]/catalogs/[catalogId]/fields/[campoId]/edit/page.tsx"), /catalogType=\{schema\.catalog\.tipo_catalogo\}/);
  assert.doesNotMatch(form, /obligatorio[^;\n]*(blockedTypes|objective)/i, "Obligatorio no es un requisito de objetivos");
});

test("edicion: el payload no depende del tipo de catalogo (etiqueta y obligatorio se envian como siempre)", async () => {
  const sent = [];
  const base = { isCalculated: false, etiqueta: "Mes objetivo", currentOrden: 2, currentTipo: "DATE", selectedTipo: "DATE", obligatorio: false, typeLock: "free", formulaChanged: false, draft: {}, fields: [] };

  assert.deepEqual((await submitFieldEdit(base, async (payload) => (sent.push(payload), { ok: true, json: async () => ({}) }))).outcome, "saved");
  assert.deepEqual(sent[0], { etiqueta: "Mes objetivo", tipo: "DATE", obligatorio: false, orden: 2 });
});

// --- errores estables --------------------------------------------------------------------------------------------------------------------

const unmetBody = { detail: { code: "OBJECTIVE_REQUIREMENTS_UNMET", message: "texto del servidor que NO se usa", missing_types: ["DATE", "NUMERIC"] } };
const requiredBody = (extra = {}) => ({ detail: { code: "OBJECTIVE_REQUIRED_FIELD", message: "texto del servidor que NO se usa", required_type: "DATE", campo_id: "c-1", ...extra } });

test("OBJECTIVE_REQUIRED_FIELD se mapea por required_type (no por el texto) y por operacion", () => {
  const failure = parseStructureFailure(409, requiredBody(), "delete");

  assert.deepEqual(failure, {
    kind: "objective-required", requiredType: "DATE", campoId: "c-1",
    message: "Este campo no se puede eliminar porque es el único campo Fecha requerido por el catálogo de objetivos.",
  });
  assert.equal(parseStructureFailure(409, requiredBody({ required_type: "NUMERIC" }), "type-change").message, "No se puede cambiar el tipo de este campo porque es el único campo Decimal requerido por el catálogo de objetivos.");
  assert.equal(parseStructureFailure(409, requiredBody({ required_type: "STRING" })).message, "Esta operación no se puede completar porque deja al catálogo de objetivos sin su único campo Texto requerido.");
  assert.doesNotMatch(JSON.stringify(failure), /servidor que NO se usa/);
  assert.equal(CODE_OBJECTIVE_REQUIRED_FIELD, "OBJECTIVE_REQUIRED_FIELD");
  assert.deepEqual([requiredTypeName("STRING"), requiredTypeName("DATE"), requiredTypeName("NUMERIC"), requiredTypeName("X")], ["Texto", "Fecha", "Decimal", "X"]);
  assert.match(objectiveRequiredMessage(null), /campo mínimo requerido/);
});

test("OBJECTIVE_REQUIREMENTS_UNMET es una condicion de configuracion con los tipos que faltan", () => {
  const failure = parseStructureFailure(409, unmetBody);

  assert.deepEqual(failure, { kind: "objective-unmet", missingTypes: ["DATE", "NUMERIC"], message: MSG_OBJECTIVE_UNMET });
  assert.equal(MSG_OBJECTIVE_UNMET, "El catálogo aún no cumple los campos mínimos para crear la tabla.");
  assert.equal(CODE_OBJECTIVE_REQUIREMENTS_UNMET, "OBJECTIVE_REQUIREMENTS_UNMET");
  assert.deepEqual(parseStructureFailure(409, { detail: { code: "OBJECTIVE_REQUIREMENTS_UNMET", message: "x" } }).missingTypes, []);
});

test("un conflicto de infraestructura NO se confunde con la regla funcional de objetivos", () => {
  const conflict = parseStructureFailure(409, { detail: { code: "FIELD_STRUCTURE_CONFLICT", message: "otra operacion" } });

  assert.equal(conflict.kind, "structure-conflict");
  assert.notEqual(conflict.kind, "objective-required");
  assert.equal(parseStructureFailure(409, requiredBody()).kind, "objective-required");
});

test("CATALOG_TYPE_INVALID y OBJECTIVE_IMAGES_NOT_ALLOWED se muestran como error general con el codigo estable", () => {
  const invalid = parseStructureFailure(400, { detail: { code: "CATALOG_TYPE_INVALID", message: "x" } });
  const images = parseStructureFailure(400, { detail: { code: "OBJECTIVE_IMAGES_NOT_ALLOWED", message: "x" } });
  const importing = parseStructureFailure(400, { detail: { code: "CATALOG_TYPE_IMPORT_NOT_SUPPORTED", message: "x" } });

  assert.deepEqual([invalid.kind, invalid.code], ["catalog-type", "CATALOG_TYPE_INVALID"]);
  assert.match(invalid.message, /tipo de catálogo no es válido/);
  assert.equal(images.message, "Los catálogos de objetivos no admiten imágenes.");
  assert.match(importing.message, /solo está disponible para catálogos normales/);
});

test("los errores anteriores se interpretan como siempre (texto plano, objeto con message, red)", () => {
  assert.deepEqual(parseStructureFailure(409, { detail: "Ya existe" }), { kind: "global", message: "Ya existe", status: 409 });
  assert.equal(parseStructureFailure(500, null).kind, "global");
  assert.equal(parseStructureFailure(409, { detail: { code: "FIELD_ORDER_CONFLICT", message: "m" } }).kind, "order-conflict");
});

// --- eliminar: estado desactualizado, loading y reintento ------------------------------------------------------------------------------

const response = (ok, status, body) => ({ ok, status, json: async () => body });

test("eliminar: aunque la interfaz no proteja (estado desactualizado), el 409 del backend se muestra con required_type", async () => {
  const result = await submitFieldDelete(async () => response(false, 409, requiredBody()));

  assert.deepEqual(result, { outcome: "failed", message: "Este campo no se puede eliminar porque es el único campo Fecha requerido por el catálogo de objetivos." });
});

test("eliminar: el error cierra el flujo sin exito y un reintento posterior puede confirmar", async () => {
  const results = [];
  const answers = [response(false, 409, requiredBody()), response(true, 200, { status: "ok" })];

  for (const answer of answers) {
    results.push((await submitFieldDelete(async () => answer)).outcome);
  }

  assert.deepEqual(results, ["failed", "deleted"]);
  assert.deepEqual(await submitFieldDelete(async () => response(false, 409, { detail: "Lo usan campos calculados" })), { outcome: "failed", message: "Lo usan campos calculados" }, "los motivos de siempre no cambian");
  assert.equal((await submitFieldDelete(async () => response(false, 500, null))).message, "No se pudo eliminar el campo");
});

test("DeleteCatalogFieldButton mantiene su loader y su dialogo; el motivo llega por submitFieldDelete", () => {
  const button = source("components/DeleteCatalogFieldButton.tsx");

  assert.match(button, /submitFieldDelete\(/);
  assert.match(button, /loading=\{deleting\}/);
  assert.match(button, /busy\.current/);
  assert.match(source("lib/fieldEdit.ts"), /parseStructureFailure\(response\.status, await bodyOf\(response\), "delete"\)/);
});

test("editar: el 409 de cambio de tipo en objetivos se explica como cambio de tipo", async () => {
  const input = { isCalculated: false, etiqueta: "E", currentOrden: 2, currentTipo: "DATE", selectedTipo: "STRING", obligatorio: false, typeLock: "free", formulaChanged: false, draft: {}, fields: [] };
  const result = await submitFieldEdit(input, async () => response(false, 409, requiredBody()));

  assert.equal(result.outcome, "failed");
  assert.equal(result.reload, false, "no es un conflicto de infraestructura: no pide recargar");
  assert.match(result.message, /No se puede cambiar el tipo de este campo porque es el único campo Fecha requerido/);

  const conflict = await submitFieldEdit(input, async () => response(false, 409, { detail: { code: "FIELD_STRUCTURE_CONFLICT", message: "m" } }));

  assert.equal(conflict.reload, true);
});

// --- crear tabla --------------------------------------------------------------------------------------------------------------------------

test("crear tabla: objetivo incompleto muestra el mensaje y los faltantes (missing_types), no un error del sistema", () => {
  const button = source("components/CreateTableButton.tsx");

  assert.match(button, /failure\.kind === "objective-unmet"/);
  assert.match(button, /setUnmet\(\{ message: failure\.message, missing: failure\.missingTypes \}\)/);
  assert.match(button, /<p className="mt-1">Falta:<\/p>/);
  assert.match(button, /requiredTypeName\(type\)/);
  assert.match(button, /<Alert tone="warning"[^>]*data-objective-unmet/);
  assert.doesNotMatch(button, /data\.detail \|\|/, "ya no se lanza el objeto detail como texto");

  const failure = parseStructureFailure(409, unmetBody);

  assert.deepEqual(failure.missingTypes.map(requiredTypeName), ["Fecha", "Decimal"]);
});

test("crear tabla: objetivo completo y catalogo Normal conservan su flujo y sus mensajes", () => {
  const button = source("components/CreateTableButton.tsx");

  assert.match(button, /throw new Error\(failure\.message === MSG_REQUEST_FAILED \? MSG_TABLE_FAILED : failure\.message\)/);
  assert.match(button, /No se pudo crear\/actualizar la tabla física/);
  assert.equal(parseStructureFailure(400, { detail: "La configuración de imágenes no es válida" }).message, "La configuración de imágenes no es válida");
  assert.equal(parseStructureFailure(409, { detail: "La tabla física del catálogo está desactualizada." }).kind, "global");
});
