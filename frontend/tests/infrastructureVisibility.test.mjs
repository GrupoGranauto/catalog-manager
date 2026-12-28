// Metadata de infraestructura (BigQuery, FTPS, almacenamiento): el backend decide quien la recibe; la interfaz dibuja solo lo que llego (`npm test`).
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

import {
  TECHNICAL_FIELDS,
  hasTechnicalMetadata,
  isPresent,
  technicalFieldsIn,
} from "../src/lib/infrastructureVisibility.ts";
import { parseApiError } from "../src/lib/accessAdmin.ts";

const SRC = fileURLToPath(new URL("../src/", import.meta.url));
const source = (path) => readFileSync(join(SRC, path), "utf8");

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);

    return statSync(full).isDirectory() ? walk(full) : /\.(ts|tsx)$/.test(name) ? [full] : [];
  });
}

const FILES = walk(SRC).map((file) => ({ path: relative(SRC, file).split(sep).join("/"), text: readFileSync(file, "utf8") }));

// Respuestas tal como las envia el backend.
const VIEWER_ORGANIZATION = { organizacion_id: "o1", nombre: "Huerpel", codigo: "HUERPEL", activo: true };
const ADMIN_ORGANIZATION = {
  ...VIEWER_ORGANIZATION,
  proyecto_bigquery: "p", dataset_catalogos: "d", ruta_ftp_base: "/x/", url_publica_base: "https://h",
};
const VIEWER_CATALOG = { catalogo_id: "c1", organizacion_id: "o1", nombre: "Personal", descripcion: null, permite_imagenes: true, campo_nombre_imagen: "NOMBRE", activo: true };
const ADMIN_CATALOG = { ...VIEWER_CATALOG, proyecto_bigquery: "p", dataset_bigquery: "d", tabla_bigquery: "t", ruta_imagenes: null, url_publica_imagenes: null };

// --- el payload ---------------------------------------------------------------------------------------------------------

test("la respuesta de un VIEWER o EDITOR no contiene ningun campo tecnico (ausente, no null)", () => {
  for (const payload of [
    { total: 1, data: [VIEWER_ORGANIZATION] },
    { total: 1, data: [VIEWER_CATALOG] },
    { catalog: VIEWER_CATALOG, fields: [{ campo_id: "f", nombre_campo: "NOMBRE", tipo: "STRING" }] },
  ]) {
    assert.deepEqual(technicalFieldsIn(payload), []);
    assert.equal(hasTechnicalMetadata(payload), false);
    assert.doesNotMatch(JSON.stringify(payload), /bigquery|dataset|ftp|storage|logo_ruta/i);
  }
});

test("un campo tecnico con valor null cuenta como presente: el backend debe omitirlo, no anularlo", () => {
  assert.deepEqual(technicalFieldsIn({ proyecto_bigquery: null }), ["proyecto_bigquery"]);
});

test("la respuesta de un ADMIN / SUPER_ADMIN si trae la metadata tecnica", () => {
  assert.deepEqual(technicalFieldsIn(ADMIN_ORGANIZATION), ["dataset_catalogos", "proyecto_bigquery", "ruta_ftp_base", "url_publica_base"]);
  assert.deepEqual(technicalFieldsIn({ data: [ADMIN_CATALOG] }), ["dataset_bigquery", "proyecto_bigquery", "ruta_imagenes", "tabla_bigquery", "url_publica_imagenes"]);
  assert.equal(hasTechnicalMetadata(ADMIN_ORGANIZATION), true);
});

test("technicalFieldsIn recorre listas y objetos anidados", () => {
  assert.deepEqual(technicalFieldsIn({ a: [{ b: { tabla_bigquery: "x" } }, { storage_id: "s" }] }), ["storage_id", "tabla_bigquery"]);
  assert.deepEqual(technicalFieldsIn(null), []);
  assert.deepEqual(technicalFieldsIn("tabla_bigquery"), []);
});

test("isPresent distingue ausente de null", () => {
  assert.equal(isPresent(undefined), false);
  assert.equal(isPresent(null), true);
  assert.equal(isPresent("x"), true);
});

// --- lo que se dibuja ---------------------------------------------------------------------------------------------------

test("VIEWER/EDITOR: las condiciones de dibujo del bloque tecnico son falsas; ADMIN/SUPER_ADMIN: verdaderas", () => {
  const guards = [
    (org) => org.proyecto_bigquery !== undefined,
    (org) => org.dataset_catalogos !== undefined,
    (org) => org.ruta_ftp_base !== undefined,
  ];

  for (const guard of guards) {
    assert.equal(guard(VIEWER_ORGANIZATION), false);      // VIEWER y EDITOR reciben el mismo DTO funcional
    assert.equal(guard(ADMIN_ORGANIZATION), true);        // ADMIN y SUPER_ADMIN
  }

  assert.equal(VIEWER_CATALOG.tabla_bigquery !== undefined, false);
  assert.equal(ADMIN_CATALOG.tabla_bigquery !== undefined, true);
});

test("la pagina de organizacion solo dibuja Proyecto BigQuery, Dataset y Ruta FTP si el backend envio el campo", () => {
  const code = source("app/organizations/[organizationId]/page.tsx");

  for (const [label, guard] of [
    ["Proyecto BigQuery", "organization.proyecto_bigquery !== undefined"],
    ["Dataset", "organization.dataset_catalogos !== undefined"],
    ["Ruta FTP", "organization.ruta_ftp_base !== undefined"],
  ]) {
    const at = code.indexOf(`label="${label}"`);

    assert.ok(at > 0, label);
    assert.ok(code.lastIndexOf(guard, at) > code.lastIndexOf("<MetaItem", at - 1) - 400 && code.lastIndexOf(guard, at) > 0, `${label} sin guarda`);
    assert.ok(at - code.lastIndexOf(guard, at) < 200, `${label}: la guarda debe estar justo antes`);
  }

  assert.match(code, /catalog\.tabla_bigquery !== undefined/);
  assert.match(code, /label="Código" value=\{organization\.codigo \?\? null\}/);        // el codigo es metadata administrativa: dentro del bloque que solo ve ADMIN/SUPER_ADMIN
});

test("la tarjeta de organizacion y el buscador no usan el proyecto de BigQuery si no llego", () => {
  const code = source("components/OrganizationsGrid.tsx");

  assert.match(code, /organization\.proyecto_bigquery !== undefined/);
  assert.match(code, /\[org\.nombre, org\.codigo\]\.some/);
  assert.match(code, /organization\.codigo !== undefined/);                    // el codigo solo se dibuja si el backend lo envio
  assert.doesNotMatch(code, /org\.proyecto_bigquery/);
});

test("la pagina de registros solo dibuja la tabla si llego", () => {
  const code = source("app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx");

  assert.match(code, /value: tablaBigquery/);                                  // PageMeta omite los datos vacios: sin la tabla no queda fila ni hueco
});

test("la metadata tecnica no se oculta con CSS: nada de hidden / display:none / sr-only junto a campos tecnicos", () => {
  for (const { path, text } of FILES) {
    for (const field of TECHNICAL_FIELDS) {
      for (const match of text.matchAll(new RegExp(`.{0,120}${field}.{0,120}`, "g"))) {
        assert.doesNotMatch(match[0], /display:\s*none|className="hidden|\bsr-only\b|hidden=\{/, `${path}: ${field}`);
      }
    }
  }
});

// --- revision estatica de usos ------------------------------------------------------------------------------------------

// Clasificacion de cada archivo que nombra un campo tecnico. Uno nuevo sin clasificar rompe la prueba.
const CLASSIFIED = {
  "lib/infrastructureVisibility.ts": "lista de campos tecnicos (no los muestra)",
  "types/organization.ts": "tipos (campos opcionales: ausentes para VIEWER/EDITOR)",
  "types/catalog.ts": "tipos (campos opcionales: ausentes para VIEWER/EDITOR)",
  "services/catalogSchema.ts": "solo un comentario",
  "components/OrganizationsGrid.tsx": "compartido: dibuja solo si el campo llego",
  "app/organizations/[organizationId]/page.tsx": "compartido: dibuja solo si el campo llego",
  "app/organizations/[organizationId]/catalogs/[catalogId]/page.tsx": "compartido: dibuja solo si el campo llego",
  "app/organizations/[organizationId]/catalogs/[catalogId]/fields/page.tsx": "compartido: PageMeta omite el dato si no llego",
  "components/OrganizationForm.tsx": "SUPER_ADMIN (alta y edicion de organizaciones; ruta protegida en el backend)",
  "components/NewCatalogForm.tsx": "ADMIN (alta de catalogos: MANAGE_CATALOG en el backend)",
  "lib/catalogDataset.ts": "ADMIN (opciones y payload de dataset al crear/importar; GET catalog-datasets exige MANAGE_CATALOG en el backend)",
  "components/CatalogDatasetSelector.tsx": "ADMIN (selector de destino en el alta; proyecto de solo lectura que devuelve el backend a quien puede crear catalogos)",
  "lib/catalogType.ts": "ADMIN (cuerpo de POST /catalogs al crear: permite_imagenes; MANAGE_CATALOG en el backend)",
  "app/organizations/[organizationId]/catalogs/inactive/page.tsx": "ADMIN (catalogos inactivos y borrado; VIEWER/EDITOR no reciben inactivos)",
  "components/access/DeletionRequestsList.tsx": "SUPER_ADMIN (solicitudes de borrado: pagina y Configuracion; lectura solo SUPER_ADMIN en el backend)",
  "services/deletionRequests.ts": "SUPER_ADMIN (tipo de la respuesta de solicitudes de borrado)",
};

test("todo archivo del frontend que nombra un campo tecnico esta clasificado", () => {
  const pattern = new RegExp(TECHNICAL_FIELDS.join("|"));
  const using = FILES.filter(({ text }) => pattern.test(text)).map(({ path }) => path).sort();

  assert.deepEqual(using, Object.keys(CLASSIFIED).sort());
});

test("logo_ruta y storage_config no aparecen en ningun componente: el logo llegara como URL logica", () => {
  for (const { path, text } of FILES) {
    if (path === "lib/infrastructureVisibility.ts") continue;

    assert.doesNotMatch(text, /logo_ruta|storage_config|FTP_HOST|storage_id/, path);
  }
});

test("las pantallas compartidas por todos los roles no leen metadata tecnica sin guarda", () => {
  const SHARED = [
    "components/AuditLog.tsx", "components/RecordsTable.tsx", "components/DynamicRecordForm.tsx", "components/ExportButton.tsx",
    "components/ImportRecordsForm.tsx", "components/ImageStatus.tsx", "components/shell/Sidebar.tsx", "components/shell/Topbar.tsx",
    "components/shell/ShellContext.tsx", "services/records.ts", "services/catalogs.ts", "services/organizations.ts",
  ];

  for (const path of SHARED) {
    assert.doesNotMatch(source(path), new RegExp(TECHNICAL_FIELDS.join("|")), path);
  }
});

test("la administracion de accesos no necesita ni pide infraestructura", () => {
  for (const path of ["components/access/AccessManager.tsx", "components/access/EditAccessDialog.tsx", "components/access/GrantAccessDialog.tsx", "services/access.ts"]) {
    assert.doesNotMatch(source(path), new RegExp(TECHNICAL_FIELDS.join("|")), path);
  }
});

test("la subida de imagenes sigue siendo frontend -> backend: el cliente no recibe ni envia datos del FTPS", () => {
  for (const path of ["components/ImageStatus.tsx", "components/DynamicRecordForm.tsx"]) {
    assert.doesNotMatch(source(path), /ftp|ruta_|public_html/i, path);
  }
});

// --- pagina antigua de roles --------------------------------------------------------------------------------------------

test("la pagina antigua de roles solo concede ADMIN y dirige a Accesos para VIEWER/EDITOR", () => {
  const form = source("components/AssignRoleForm.tsx");

  assert.match(form, /const ROLES = \["ADMIN"\]/);
  assert.match(form, /href="\/accesos"/);
  assert.match(form, /Administrar desde Accesos/);
  assert.doesNotMatch(form, /VIEWER"|EDITOR"/);
});

test("la pagina antigua entiende los errores {code, message} del servicio central", () => {
  for (const path of ["components/AssignRoleForm.tsx", "components/RevokeRoleButton.tsx"]) {
    assert.match(source(path), /parseApiError\(/, path);
    assert.doesNotMatch(source(path), /errorData\.detail\s*\|\|/, path);
  }

  assert.equal(
    parseApiError(400, { detail: { code: "USE_ACCESS_ADMIN", message: "VIEWER y EDITOR se conceden desde Accesos: necesitan al menos un catálogo." } }, "x").message,
    "VIEWER y EDITOR se conceden desde Accesos: necesitan al menos un catálogo."
  );
});

test("la pagina antigua sigue existiendo", () => {
  assert.ok(source("app/organizations/[organizationId]/roles/page.tsx").includes("Roles y usuarios"));
});
