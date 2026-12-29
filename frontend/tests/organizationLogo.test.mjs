// Logo por organizacion: logica pura (cache, fallback, URL de objeto) y comprobaciones de los componentes (`npm test`). La ruta fisica del archivo nunca llega al navegador.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { beforeEach, test } from "node:test";

import { parseShellPath } from "../src/components/shell/routes.ts";
import {
  LOGO_ACCEPT,
  LOGO_CHANGED_EVENT,
  LOGO_MAX_BYTES,
  MSG_LOGO_FORMAT,
  MSG_LOGO_SIZE,
  announceLogoChanged,
  bindLogoObjectUrl,
  clearOrganizationLogos,
  rememberLogoState,
  shouldRequestLogo,
  hasCachedLogo,
  invalidateOrganizationLogo,
  loadOrganizationLogo,
  logoUrl,
  resolveBrandLogo,
  validateLogoFile,
} from "../src/lib/organizationLogo.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const API = "http://api.test";
const image = (type = "image/png") => new Blob([new Uint8Array([1, 2, 3, 4])], { type });

// Un "backend" falso: cuenta las peticiones y responde lo que se le diga por organizacion.
function backend(responses) {
  const calls = [];
  const fetcher = async (url) => {
    calls.push(url);
    const handler = responses[url.split("/organizations/")[1].split("/")[0]];

    if (handler instanceof Error) {
      throw handler;
    }

    return handler;
  };

  return { calls, fetcher };
}

const ok = (blob = image()) => ({ ok: true, status: 200, blob: async () => blob });
const status = (code) => ({ ok: false, status: code, blob: async () => new Blob([]) });

beforeEach(() => clearOrganizationLogos());

// --- que logo se dibuja ------------------------------------------------------------------------------------------------------------------

test("inicio y paginas sin organizacion: logo general", () => {
  for (const path of ["/", "/accesos", "/accesos/", "/errors", "/deletion-requests", "/organizations/new", "/login"]) {
    assert.equal(parseShellPath(path).orgId, null, path);
    assert.deepEqual(resolveBrandLogo(parseShellPath(path).orgId, { organizationId: "A", url: "blob:a" }), { kind: "default" }, path);
  }
});

test("la organizacion se deriva de la URL en todas las paginas anidadas (sin un segundo estado)", () => {
  for (const path of [
    "/organizations/A",
    "/organizations/A/roles",
    "/organizations/A/audit",
    "/organizations/A/edit",
    "/organizations/A/catalogs/new",
    "/organizations/A/catalogs/inactive",
    "/organizations/A/catalogs/c1",
    "/organizations/A/catalogs/c1/fields",
    "/organizations/A/catalogs/c1/fields/new",
    "/organizations/A/catalogs/c1/import",
    "/organizations/A/catalogs/c1/records/r1/edit",
  ]) {
    assert.equal(parseShellPath(path).orgId, "A", path);
    assert.deepEqual(resolveBrandLogo("A", { organizationId: "A", url: "blob:a" }), { kind: "organization", organizationId: "A", url: "blob:a" });
  }
});

test("organizacion con logo: su logo; sin logo: el general", () => {
  assert.deepEqual(resolveBrandLogo("A", { organizationId: "A", url: "blob:a" }), { kind: "organization", organizationId: "A", url: "blob:a" });
  assert.deepEqual(resolveBrandLogo("A", null), { kind: "default" });
});

test("navegacion Org A -> Org B: el logo de A nunca se muestra en B", () => {
  const logoA = { organizationId: "A", url: "blob:a" };

  assert.equal(resolveBrandLogo("A", logoA).kind, "organization");
  assert.deepEqual(resolveBrandLogo("B", logoA), { kind: "default" });                       // B aun no cargo: general, no el de A
  assert.deepEqual(resolveBrandLogo("B", { organizationId: "B", url: "blob:b" }), { kind: "organization", organizationId: "B", url: "blob:b" });
});

test("navegacion Org -> inicio: logo general", () => {
  assert.deepEqual(resolveBrandLogo(null, { organizationId: "A", url: "blob:a" }), { kind: "default" });
});

// --- descarga, errores y cache -------------------------------------------------------------------------------------------------------

test("el logo se pide con la URL logica del backend, sin ninguna ruta fisica", () => {
  assert.equal(logoUrl(API, "org 1/x"), `${API}/organizations/org%201%2Fx/logo`);

  for (const fragment of ["public_html", "_branding", "logo_ruta", "ftp"]) {
    assert.ok(!logoUrl(API, "A").includes(fragment), fragment);
  }
});

test("organizacion con logo: devuelve el Blob", async () => {
  const { fetcher } = backend({ A: ok() });
  const blob = await loadOrganizationLogo(API, "A", fetcher);

  assert.equal(blob?.type, "image/png");
});

test("sin logo (404): null y el resultado se recuerda (no se insiste)", async () => {
  const { calls, fetcher } = backend({ A: status(404) });

  assert.equal(await loadOrganizationLogo(API, "A", fetcher), null);
  assert.equal(await loadOrganizationLogo(API, "A", fetcher), null);
  assert.equal(calls.length, 1);
});

test("fallo de la peticion (red caida, 503, 403, 500): null, nunca lanza, y se reintenta despues", async () => {
  for (const response of [new TypeError("Failed to fetch"), status(503), status(403), status(500)]) {
    clearOrganizationLogos();
    const { calls, fetcher } = backend({ A: response });

    assert.equal(await loadOrganizationLogo(API, "A", fetcher), null);
    assert.equal(hasCachedLogo("A"), false);                                    // un fallo transitorio no queda grabado
    await loadOrganizationLogo(API, "A", fetcher);
    assert.equal(calls.length, 2);
  }
});

test("respuesta que no es una imagen o esta vacia: logo general", async () => {
  for (const blob of [new Blob(["<html>"], { type: "text/html" }), new Blob([], { type: "image/png" }), new Blob([new Uint8Array([1])], { type: "" })]) {
    clearOrganizationLogos();
    const { fetcher } = backend({ A: ok(blob) });

    assert.equal(await loadOrganizationLogo(API, "A", fetcher), null);
  }
});

test("cache por organizacion durante la sesion: una descarga por logo", async () => {
  const { calls, fetcher } = backend({ A: ok(), B: ok(image("image/webp")) });

  await Promise.all([loadOrganizationLogo(API, "A", fetcher), loadOrganizationLogo(API, "A", fetcher)]);      // dos Sidebars (escritorio y menu)
  await loadOrganizationLogo(API, "A", fetcher);
  await loadOrganizationLogo(API, "B", fetcher);

  assert.deepEqual(calls.map((url) => url.split("/organizations/")[1]), ["A/logo", "B/logo"]);
  assert.equal((await loadOrganizationLogo(API, "B", fetcher)).type, "image/webp");
});

test("cambiar o quitar el logo invalida la cache de esa organizacion (y solo de esa)", async () => {
  const { calls, fetcher } = backend({ A: ok(), B: ok() });

  await loadOrganizationLogo(API, "A", fetcher);
  await loadOrganizationLogo(API, "B", fetcher);
  invalidateOrganizationLogo("A");

  assert.equal(hasCachedLogo("A"), false);
  assert.equal(hasCachedLogo("B"), true);

  await loadOrganizationLogo(API, "A", fetcher);
  assert.equal(calls.length, 3);
});

test("announceLogoChanged invalida la cache y avisa a los componentes abiertos", async () => {
  const { fetcher } = backend({ A: ok() });
  await loadOrganizationLogo(API, "A", fetcher);

  const events = [];
  announceLogoChanged("A", { dispatchEvent: (event) => (events.push(event), true) });

  assert.equal(hasCachedLogo("A"), false);
  assert.equal(events[0].type, LOGO_CHANGED_EVENT);
  assert.deepEqual(events[0].detail, { organizationId: "A" });
});

// --- URL de objeto ------------------------------------------------------------------------------------------------------------------------

test("la URL de objeto se revoca al liberar (una sola vez)", () => {
  const created = [];
  const revoked = [];
  const api = { createObjectURL: (blob) => (created.push(blob), `blob:mock/${created.length}`), revokeObjectURL: (url) => revoked.push(url) };

  const bound = bindLogoObjectUrl(image(), api);

  assert.equal(bound.url, "blob:mock/1");
  assert.deepEqual(revoked, []);

  bound.release();
  bound.release();

  assert.deepEqual(revoked, ["blob:mock/1"]);
});

test("cada pantalla crea y revoca su propia URL: la cache guarda Blobs, no URLs", async () => {
  const { fetcher } = backend({ A: ok() });
  const revoked = [];
  const api = { createObjectURL: () => `blob:mock/${Math.random()}`, revokeObjectURL: (url) => revoked.push(url) };

  const first = bindLogoObjectUrl(await loadOrganizationLogo(API, "A", fetcher), api);
  const second = bindLogoObjectUrl(await loadOrganizationLogo(API, "A", fetcher), api);

  first.release();                                                              // la otra pantalla sigue viendo su logo

  assert.deepEqual(revoked, [first.url]);
  assert.notEqual(first.url, second.url);
});

// --- validacion previa --------------------------------------------------------------------------------------------------------------------

test("validacion previa del archivo: formatos y 2 MB", () => {
  assert.equal(LOGO_MAX_BYTES, 2 * 1024 * 1024);

  for (const name of ["a.png", "A.PNG", "a.jpg", "a.jpeg", "a.webp"]) {
    assert.equal(validateLogoFile({ name, size: 1000 }), null, name);
  }

  for (const name of ["a.svg", "a.gif", "a.php", "a.png.php", "a", "a.exe", ""]) {
    assert.equal(validateLogoFile({ name, size: 1000 }), MSG_LOGO_FORMAT, name);
  }

  assert.equal(validateLogoFile({ name: "a.png", size: LOGO_MAX_BYTES }), null);
  assert.equal(validateLogoFile({ name: "a.png", size: LOGO_MAX_BYTES + 1 }), MSG_LOGO_SIZE);
  assert.ok(!LOGO_ACCEPT.includes("svg"));
});

// --- componentes --------------------------------------------------------------------------------------------------------------------------

test("el logo no usa <img src> directo al backend: pasa por authFetch y un Blob", () => {
  const hook = source("lib/useOrganizationLogo.ts");
  const lib = source("lib/organizationLogo.ts");

  assert.match(hook, /loadOrganizationLogo\(API_URL, organizationId, authFetch\)/);
  assert.match(hook, /bindLogoObjectUrl\(blob\)/);
  assert.match(lib, /URL\.createObjectURL|api\.createObjectURL/);

  for (const code of [hook, source("components/shell/BrandLogo.tsx"), source("components/OrganizationLogoManager.tsx")]) {
    assert.doesNotMatch(code, /<img\b/);
    assert.doesNotMatch(code, /src=\{`?\$?\{?API_URL/);
    assert.doesNotMatch(code, /\bfetch\(/);
  }
});

test("la URL de objeto se revoca al cambiar de organizacion o desmontar", () => {
  const hook = source("lib/useOrganizationLogo.ts");

  assert.match(hook, /return \(\) => \{\s*cancelled = true;\s*bound\?\.release\(\);\s*setLogo\(null\);/);
  assert.match(hook, /\[organizationId, refresh, request\]/);
});

test("un fallo del logo cae al logo general: nunca bloquea la navegacion", () => {
  const hook = source("lib/useOrganizationLogo.ts");
  const brand = source("components/shell/BrandLogo.tsx");

  assert.doesNotMatch(hook, /throw |signOut|router\.|redirect/);
  assert.match(brand, /onError=\{\(\) => setFailedUrl\(brand\.url\)\}/);                      // imagen rota -> logo general
  assert.match(brand, /return <ThemedWordmark className="w-40" onDark \/>;/);          // DEFAULT_LOGO (el menu lateral es negro: version blanca)
  assert.match(source("components/ui/OrganizationLogoSurface.tsx"), /object-contain/);      // object-fit: contain (la superficie compartida)
  assert.match(brand, /<OrganizationLogoSurface[\s\S]*?variant="sidebar"/);
});

test("el logo se muestra sobre una superficie de la paleta (nunca blanco puro) y sin tocar el archivo", () => {
  const surface = source("components/ui/OrganizationLogoSurface.tsx");
  const brand = source("components/shell/BrandLogo.tsx");
  const manager = source("components/OrganizationLogoManager.tsx");

  assert.match(surface, /bg-primary-soft/);
  assert.doesNotMatch(surface, /bg-surface|#fff/i);
  assert.doesNotMatch(surface.replace(/const (MENU|PALETTE)_PLATE = [^;]+;/g, ""), /bg-white/);   // blanco solo en la placa de logos de varios colores
  assert.doesNotMatch(brand + manager, /bg-white/);
  assert.match(manager, /<OrganizationLogoSurface[\s\S]*?variant="preview"/);
  assert.doesNotMatch(surface, /canvas|getImageData|toDataURL|crop/i);                         // sin procesar ni detectar transparencia
});

test("el Sidebar deriva la organizacion de la URL y no mantiene otro estado", () => {
  const sidebar = source("components/shell/Sidebar.tsx");

  assert.match(sidebar, /<BrandLogo organizationId=\{orgId\}/);
  assert.match(sidebar, /parseShellPath\(pathname\)/);
  assert.doesNotMatch(sidebar, /<Wordmark/);                                                // el logo general vive en BrandLogo
});

test("el logo no se guarda en localStorage ni en la URL", () => {
  for (const path of ["lib/organizationLogo.ts", "lib/useOrganizationLogo.ts", "components/shell/BrandLogo.tsx", "components/OrganizationLogoManager.tsx"]) {
    assert.doesNotMatch(source(path), /localStorage|sessionStorage|indexedDB|document\.cookie/, path);
  }
});

test("los componentes nunca nombran la ruta fisica ni la referencia interna", () => {
  for (const path of ["lib/organizationLogo.ts", "lib/useOrganizationLogo.ts", "components/shell/BrandLogo.tsx", "components/OrganizationLogoManager.tsx"]) {
    assert.doesNotMatch(source(path), /logo_ruta|ruta_ftp|public_html|_branding|FTP_HOST|FTP_USER/, path);
  }
});

test("VIEWER y EDITOR no ven controles: el logo se administra en Editar organizacion y solo con la capacidad administrativa", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");
  const settings = source("components/OrganizationSettings.tsx");

  assert.doesNotMatch(page, /OrganizationLogoManager/);
  assert.match(settings, /\{sections\.logo && <OrganizationLogoManager organizationId=\{organizationId\}/);
});

test("ADMIN y SUPER_ADMIN: subir, cambiar y quitar usan las rutas acordadas con authFetch", () => {
  const code = source("components/OrganizationLogoManager.tsx");

  assert.match(code, /authFetch\(logoUrl\(API_URL, organizationId\), \{ method: "PUT", body: form \}\)/);
  assert.match(code, /form\.append\("file", file\)/);
  assert.match(code, /authFetch\(logoUrl\(API_URL, organizationId\), \{ method: "DELETE" \}\)/);
  assert.match(code, /Reemplazar logo/);
  assert.match(code, /Eliminar logo/);
  assert.match(code, /<ConfirmDialog/);
  assert.match(code, /announceLogoChanged\(organizationId\)/);                               // invalida la cache y refresca
  assert.doesNotMatch(code, /is_super_admin|appUser|SuperAdminOnly|SUPER_ADMIN|VIEWER|EDITOR/);   // el rol no se decide en React
});

test("previsualizacion del archivo elegido, con la URL de objeto revocada", () => {
  const code = source("components/OrganizationLogoManager.tsx");

  assert.match(code, /bindLogoObjectUrl\(next\)/);
  assert.match(code, /boundRef\.current\?\.release\(\)/);
  assert.match(code, /validateLogoFile\(selected\)/);
  assert.doesNotMatch(code, /canvas|crop|resize|cropper/i);                                 // sin recorte ni editor en esta fase
});

test("no se toca el logo ni el diseno general fuera del Sidebar", () => {
  assert.match(source("components/ui/Wordmark.tsx"), /auto-insights-logo-white\.png/);
});

// --- tiene_logo ---------------------------------------------------------------------------------------------------------------------------

test("tiene_logo: false no se pide, true se pide, ausente (API anterior) se pide y la lista sin llegar espera", () => {
  assert.equal(shouldRequestLogo("A", false), false);
  assert.equal(shouldRequestLogo("A", true), true);
  assert.equal(shouldRequestLogo("A", undefined), true);
  assert.equal(shouldRequestLogo("A"), true);
  assert.equal(shouldRequestLogo("A", null), false);
});

test("tiene_logo: un alta o una baja en esta pestaña mandan sobre la lista ya leída y se olvidan al limpiar", () => {
  rememberLogoState("A", true);
  assert.equal(shouldRequestLogo("A", false), true);
  assert.equal(shouldRequestLogo("B", false), false);

  rememberLogoState("A", false);
  assert.equal(shouldRequestLogo("A", true), false);

  clearOrganizationLogos();
  assert.equal(shouldRequestLogo("A", true), true);
});

test("tiene_logo: tarjetas, cabecera, menú y administración lo reciben, y el alta y la baja lo recuerdan", () => {
  assert.match(source("components/OrganizationsGrid.tsx"), /hasLogo=\{organization\.tiene_logo\}/);
  assert.equal(source("app/organizations/[organizationId]/page.tsx").match(/hasLogo=\{organization\??\.tiene_logo\}/g).length, 2);
  assert.match(source("components/OrganizationSettings.tsx"), /listedLogo=\{organization\.tiene_logo\}/);
  assert.match(source("components/shell/BrandLogo.tsx"), /organizationLogos === null \? null : organizationLogos\[organizationId\]/);

  const manager = source("components/OrganizationLogoManager.tsx");

  assert.match(manager, /rememberLogoState\(organizationId, true\);\s*announceLogoChanged/);
  assert.match(manager, /rememberLogoState\(organizationId, false\);\s*announceLogoChanged/);
});
