// «Editar organizacion» concentra la configuracion (general, dominios, logo) y la pagina principal ya no la muestra (`npm test`). Ocultar un control NO es autorizacion: el backend decide.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { canEditOrganizationGeneral, effectiveRole, organizationSettingsSections } from "../src/lib/uiPermissions.ts";

const read = (url) => readFileSync(url, "utf8").replace(/\r\n/g, "\n");
const source = (path) => read(new URL(`../src/${path}`, import.meta.url));

const ORG = "orgA";
const user = (rol, org = ORG) => ({ is_super_admin: false, roles: [{ organizacion_id: org, rol }] });
const SUPER = { is_super_admin: true, roles: [] };
const sectionsOf = (account) => organizationSettingsSections(effectiveRole(account, ORG));

// --- pagina de la organizacion ------------------------------------------------------------------------------------------------

test("la pagina de la organizacion ya no muestra las tarjetas de dominios ni de logo", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.doesNotMatch(page, /OrganizationDomains|OrganizationLogoManager|DomainSettings|LogoSettings/);
  assert.doesNotMatch(page, /hasTechnicalMetadata/);
  assert.match(page, /response\.data\.map\(\(catalog: Catalog\)/);                            // el area de catalogos se conserva
  assert.match(page, /Catálogos \(\$\{response\.total\}\)/);
});

test("Editar organizacion solo se renderiza con capacidad administrativa (no deshabilitado) y lleva a la ruta de edicion existente", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.match(page, /<Can organizationId=\{organizationId\} capability="VIEW_ADMIN_METADATA">\s*<Link\s+href=\{`\/organizations\/\$\{organizationId\}\/edit`\}[^>]*>\s*<Pencil[^>]*\/>\s*Configurar organización/);
  assert.doesNotMatch(page, /SuperAdminOnly/);
});

// --- pantalla Editar organizacion ---------------------------------------------------------------------------------------------

test("Editar organizacion muestra configuracion general, dominios y logo, cada uno segun su permiso", () => {
  const settings = source("components/OrganizationSettings.tsx");

  assert.match(settings, /\{sections\.general && <OrganizationForm organization=\{organization\} \/>\}/);
  assert.match(settings, /\{sections\.domains && <OrganizationDomains organizationId=\{organizationId\} \/>\}/);
  assert.match(settings, /\{sections\.logo && <OrganizationLogoManager organizationId=\{organizationId\}/);
  assert.match(settings, /if \(!sections\.any\)/);                                              // sin ninguna seccion: sin acceso
  assert.doesNotMatch(settings, /is_super_admin|appUser|SuperAdminOnly|role\s*[!=]==?\s*"/);   // el rol se decide en uiPermissions, no en el componente
});

test("la ruta de edicion se reutiliza y usa la pantalla de configuracion", () => {
  const page = source("app/organizations/[organizationId]/edit/page.tsx");

  assert.match(page, /<OrganizationSettings organization=\{organization\} \/>/);
  assert.match(page, /title="Configuración de la organización"/);
  assert.match(page, /Administra la configuración disponible para esta organización\./);
  assert.match(source("components/shell/Breadcrumbs.tsx"), /edit: "Configuración"/);
});

test("los componentes de dominios y logo se reutilizan sin cambiar endpoints ni rutas", () => {
  const domains = source("components/OrganizationDomains.tsx");
  const logo = source("components/OrganizationLogoManager.tsx");

  assert.match(domains, /\/organizations\/\$\{encodeURIComponent\(organizationId\)\}\/domains/);
  assert.match(logo, /logoUrl\(API_URL, organizationId\)/);
});

// --- roles ----------------------------------------------------------------------------------------------------------------------

test("VIEWER: sin Editar organizacion, sin dominios, sin logo", () => {
  assert.deepEqual(sectionsOf(user("VIEWER")), { general: false, domains: false, logo: false, any: false });
  assert.deepEqual(sectionsOf(user("VIEWER", "otra")), { general: false, domains: false, logo: false, any: false });
});

test("EDITOR: sin Editar organizacion, sin dominios, sin logo", () => {
  assert.deepEqual(sectionsOf(user("EDITOR")), { general: false, domains: false, logo: false, any: false });
});

test("ADMIN conserva exactamente lo que ya podia: dominios y logo, pero no la edicion general (PUT /organizations es solo SUPER_ADMIN)", () => {
  assert.deepEqual(sectionsOf(user("ADMIN")), { general: false, domains: true, logo: true, any: true });
  assert.deepEqual(sectionsOf(user("ADMIN", "otra")), { general: false, domains: false, logo: false, any: false });   // el ADMIN de otra organizacion no obtiene nada
});

test("SUPER_ADMIN: configuracion general, dominios y logo", () => {
  assert.deepEqual(sectionsOf(SUPER), { general: true, domains: true, logo: true, any: true });
});

test("la edicion general sigue protegida en el backend solo para SUPER_ADMIN", () => {
  const backend = read(new URL("../../backend/app/routes/organizations.py", import.meta.url));

  assert.match(backend, /@router\.put\(\s*"\/\{organization_id\}",\s*dependencies=\[Depends\(require_super_admin\)\]/);
  assert.equal(canEditOrganizationGeneral("SUPER_ADMIN"), true);
  assert.equal(canEditOrganizationGeneral("ADMIN"), false);
});
