// Dominios de correo por organizacion: logica pura y comprobaciones de la seccion (`npm test`). Un dominio permitido nunca concede acceso.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  MSG_INVALID_DOMAIN,
  displayDomain,
  domainActions,
  domainError,
  isValidEmailDomain,
  normalizeEmailDomain,
} from "../src/lib/emailDomains.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

// Mismos casos que backend/tests/test_email_domains.py.
const NORMALIZE_VECTORS = [
  ["grupohuerpel.mx", "grupohuerpel.mx"], ["@grupohuerpel.mx", "grupohuerpel.mx"], ["GRUPOHUERPEL.MX", "grupohuerpel.mx"],
  [" @GrupoHuerpel.mx ", "grupohuerpel.mx"], ["  empresa.mx", "empresa.mx"], ["@@x.mx", "@x.mx"], ["", ""], [null, ""],
];
const VALID = ["empresa.mx", "sub.empresa.com.mx", "grupohuerpel.mx", "a-b.c-d.mx", "xn--empresa-9ta.mx", "x1.y2.co"];
const INVALID = [
  "usuario@empresa.mx", "https://empresa.mx", "http://empresa.mx", "empresa.mx/path", "empresa", "@", "@@", "", " ", "empresa .mx", "em presa.mx",
  "-empresa.mx", "empresa-.mx", ".empresa.mx", "empresa..mx", "empresa.m", "empresa.123", "1.2.3.4", "empresa.mx:8080", "empresa.mx?x=1", "emp*resa.mx",
  "a".repeat(64) + ".mx", "ñandú.mx",
];

// --- normalizacion y formato ----------------------------------------------------------------------------------------------

test("normalizeEmailDomain: trim, minusculas y sin @ inicial", () => {
  for (const [raw, expected] of NORMALIZE_VECTORS) {
    assert.equal(normalizeEmailDomain(raw), expected, String(raw));
  }
});

test("formatos validos (con o sin @ y en mayusculas)", () => {
  for (const domain of VALID) {
    assert.equal(isValidEmailDomain(domain), true, domain);
    assert.equal(isValidEmailDomain("@" + domain.toUpperCase()), true, domain);
  }
});

test("formatos invalidos: correo, esquema, ruta, sin punto, @, vacio, espacios", () => {
  for (const domain of INVALID) {
    assert.equal(isValidEmailDomain(domain), false, JSON.stringify(domain));
  }
});

test("domainError: vacio no es error de formato; invalido da el mensaje", () => {
  assert.equal(domainError(""), null);
  assert.equal(domainError("  "), null);
  assert.equal(domainError("@Empresa.mx"), null);
  assert.equal(domainError("usuario@empresa.mx"), MSG_INVALID_DOMAIN);
  assert.equal(domainError("https://empresa.mx"), MSG_INVALID_DOMAIN);
});

test("se muestra con @", () => {
  assert.equal(displayDomain("grupohuerpel.mx"), "@grupohuerpel.mx");
});

// --- acciones segun estado -------------------------------------------------------------------------------------------------

test("acciones por estado: editar, marcar principal, activar y desactivar", () => {
  assert.deepEqual(domainActions({ activo: true, principal: true }), ["edit", "disable"]);
  assert.deepEqual(domainActions({ activo: true, principal: false }), ["edit", "make-primary", "disable"]);
  assert.deepEqual(domainActions({ activo: false, principal: false }), ["edit", "enable"]);
  assert.equal(domainActions({ activo: false, principal: true }).includes("make-primary"), false);     // un inactivo no puede ser principal
});

// --- la seccion --------------------------------------------------------------------------------------------------------------

test("los dominios se administran en Editar organizacion y solo con la capacidad administrativa (VIEWER y EDITOR no los ven)", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");
  const settings = source("components/OrganizationSettings.tsx");

  assert.doesNotMatch(page, /OrganizationDomains/);
  assert.match(settings, /\{sections\.domains && <OrganizationDomains organizationId=\{organizationId\} \/>\}/);
});

test("el ADMIN ve el dominio en solo lectura: los controles dependen de can_manage del backend, no de un rol escrito en React", () => {
  const code = source("components/OrganizationDomains.tsx");

  assert.match(code, /setCanManage\(data\.can_manage === true\)/);
  assert.equal((code.match(/canManage &&/g) ?? []).length, 2);                    // botones por fila y formulario de alta
  assert.doesNotMatch(code, /is_super_admin|appUser|SuperAdminOnly|SUPER_ADMIN|VIEWER|EDITOR/);
});

test("SUPER_ADMIN: agregar, editar, marcar como principal, activar y desactivar usan las rutas acordadas", () => {
  const code = source("components/OrganizationDomains.tsx");

  assert.match(code, /\/organizations\/\$\{encodeURIComponent\(organizationId\)\}\/domains/);
  assert.match(code, /send\(base, "POST", \{ dominio: normalizeEmailDomain\(newDomain\), principal: newPrimary \}, "add"\)/);
  assert.match(code, /"PUT", \{ dominio: normalizeEmailDomain\(editing\.text\) \}/);
  assert.match(code, /"PUT", \{ principal: true \}/);
  assert.match(code, /"PUT", \{ activo: true \}/);
  assert.match(code, /void send\(`\$\{base\}\/\$\{encodeURIComponent\(id\)\}`, "DELETE", undefined, "disable"\)/);
  assert.match(code, /authFetch\(/);
  assert.doesNotMatch(code, /\bfetch\(/);
});

test("desactivar pide confirmacion y explica que no se borra nada", () => {
  const code = source("components/OrganizationDomains.tsx");

  assert.match(code, /<ConfirmDialog/);
  assert.match(code, /title="Desactivar dominio"/);
  assert.match(code, /No se borra ningún usuario, rol ni catálogo/);
});

test("el formato se valida antes de enviar (alta y edicion) y se muestran los errores del backend", () => {
  const code = source("components/OrganizationDomains.tsx");

  assert.equal((code.match(/domainError\(/g) ?? []).length, 3);                   // alta, edicion y mensaje en vivo
  assert.match(code, /parseApiError\(/);
  assert.match(code, /role="alert"/);
});

test("la seccion dice que un dominio no concede acceso y no muestra infraestructura", () => {
  const code = source("components/OrganizationDomains.tsx");

  assert.match(code, /nunca concede acceso a Catalog Manager/);
  assert.doesNotMatch(code, /proyecto|dataset|ftp|storage|logo_ruta|bigquery/i);
});

test("una organizacion sin dominio propio es valida y se explica", () => {
  assert.match(source("components/OrganizationDomains.tsx"), /no tiene un dominio propio; usa la lista global/);
});

test("el frontend no toca los Authorized domains de Firebase", () => {
  for (const path of ["components/OrganizationDomains.tsx", "lib/emailDomains.ts", "lib/firebase.ts"]) {
    assert.doesNotMatch(source(path), /authorizedDomains|authorized_domains/i, path);
  }
});
