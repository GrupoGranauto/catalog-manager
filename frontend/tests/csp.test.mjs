// A-14: pruebas de la CSP y de las cabeceras de seguridad del frontend (sin dependencias:
// `npm test` usa el runner nativo de Node; csp.ts es un modulo puro).
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import {
  HSTS_MAX_AGE_SECONDS,
  NEXT_IMAGE_STYLE_ATTR_HASH,
  buildCsp,
  originOf,
  staticSecurityHeaders,
} from "../src/lib/csp.ts";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const NONCE = "bm9uY2UtZGUtcHJ1ZWJh";
const BASE = {
  nonce: NONCE,
  apiUrl: "http://127.0.0.1:8000",
  authDomain: "base-maestra-gn.firebaseapp.com",
};

const parse = (csp) =>
  Object.fromEntries(
    csp.split("; ").map((d) => {
      const [name, ...values] = d.split(" ");
      return [name, values];
    }),
  );

const prod = (extra = {}) => parse(buildCsp({ ...BASE, isDev: false, ...extra }));
const dev = (extra = {}) => parse(buildCsp({ ...BASE, isDev: true, ...extra }));

test("produccion: directivas criticas", () => {
  const csp = prod();

  assert.deepEqual(csp["default-src"], ["'self'"]);
  assert.deepEqual(csp["object-src"], ["'none'"]);
  assert.deepEqual(csp["frame-ancestors"], ["'none'"]);
  assert.deepEqual(csp["base-uri"], ["'none'"]);
  assert.deepEqual(csp["form-action"], ["'self'"]);
  assert.deepEqual(csp["media-src"], ["'none'"]);
  assert.deepEqual(csp["font-src"], ["'self'"]);
});

test("produccion: sin 'unsafe-eval' ni 'unsafe-inline' en scripts ni estilos, sin comodines", () => {
  const raw = buildCsp({ ...BASE, isDev: false });
  const csp = parse(raw);

  assert.ok(!csp["script-src"].includes("'unsafe-eval'"));
  assert.ok(!csp["script-src"].includes("'unsafe-inline'"));
  assert.ok(!csp["style-src"].includes("'unsafe-inline'"));
  assert.ok(!raw.includes("*"));
  assert.ok(!/(^|[ ;])(https?:|data:)(?=[ ;]|$)/.test(raw), "ningun esquema suelto (https:, data:)");

  for (const directive of ["default-src", "script-src", "frame-src", "connect-src"]) {
    assert.ok(!csp[directive].includes("*"), directive);
  }
});

test("el nonce va en script-src y style-src (produccion) con 'strict-dynamic'", () => {
  const csp = prod();

  assert.ok(csp["script-src"].includes(`'nonce-${NONCE}'`));
  assert.ok(csp["script-src"].includes("'strict-dynamic'"));
  assert.ok(csp["style-src"].includes(`'nonce-${NONCE}'`));
});

test("unica excepcion de estilos en produccion: el atributo de next/image, por hash", () => {
  const csp = prod();

  assert.deepEqual(csp["style-src-attr"], ["'unsafe-hashes'", `'${NEXT_IMAGE_STYLE_ATTR_HASH}'`]);

  const expected = "sha256-" + createHash("sha256").update("color:transparent").digest("base64");

  assert.equal(NEXT_IMAGE_STYLE_ATTR_HASH, expected);
});

test("desarrollo: 'unsafe-eval' solo en script-src; 'unsafe-inline' solo en style-src", () => {
  const csp = dev();

  assert.ok(csp["script-src"].includes("'unsafe-eval'"));
  assert.ok(!csp["script-src"].includes("'unsafe-inline'"));
  assert.ok(csp["style-src"].includes("'unsafe-inline'"));
  assert.ok(csp["connect-src"].some((s) => s.startsWith("ws://")), "HMR");

  // Lo importante se conserva tambien en desarrollo.
  assert.deepEqual(csp["default-src"], ["'self'"]);
  assert.deepEqual(csp["object-src"], ["'none'"]);
  assert.deepEqual(csp["frame-ancestors"], ["'none'"]);
  assert.ok(!("upgrade-insecure-requests" in csp));
});

test("produccion no incluye WebSocket de HMR", () => {
  assert.ok(!prod()["connect-src"].some((s) => s.startsWith("ws:")));
});

test("connect-src: backend (solo el origen) y las dos APIs de Firebase Auth", () => {
  const csp = prod({ apiUrl: "https://api.example.test:8443/v1/x?y=1" });

  assert.deepEqual(csp["connect-src"], [
    "'self'",
    "https://api.example.test:8443",
    "https://identitytoolkit.googleapis.com",
    "https://securetoken.googleapis.com",
  ]);
});

test("backend invalido o ausente: cae al valor local y nunca a un comodin", () => {
  for (const apiUrl of [undefined, "", "no es url", "javascript:alert(1)", "ftp://x"]) {
    const connect = prod({ apiUrl })["connect-src"];

    assert.ok(connect.includes("http://127.0.0.1:8000"), String(apiUrl));
    assert.ok(!connect.includes("*"));
  }
});

test("frame-src: solo el authDomain de Firebase; sin authDomain, 'none'", () => {
  assert.deepEqual(prod()["frame-src"], ["https://base-maestra-gn.firebaseapp.com"]);
  assert.deepEqual(prod({ authDomain: undefined })["frame-src"], ["'none'"]);
});

test("img-src: solo 'self' y blob: (vista previa local); sin data: ni comodines", () => {
  assert.deepEqual(prod()["img-src"], ["'self'", "blob:"]);
});

test("upgrade-insecure-requests solo en produccion con backend https", () => {
  assert.ok(!("upgrade-insecure-requests" in prod()), "backend http local");
  assert.ok("upgrade-insecure-requests" in prod({ apiUrl: "https://api.example.test" }));
  assert.ok(!("upgrade-insecure-requests" in dev({ apiUrl: "https://api.example.test" })));
});

test("orígenes externos de produccion: solo backend, Identity Toolkit, Secure Token y authDomain", () => {
  const raw = buildCsp({ ...BASE, isDev: false });
  const hosts = new Set(raw.match(/https?:\/\/[^\s;]+/g));

  assert.deepEqual(
    [...hosts].sort(),
    [
      "http://127.0.0.1:8000",
      "https://base-maestra-gn.firebaseapp.com",
      "https://identitytoolkit.googleapis.com",
      "https://securetoken.googleapis.com",
    ].sort(),
  );
});

test("originOf", () => {
  assert.equal(originOf("https://a.b:9/c?d"), "https://a.b:9");
  assert.equal(originOf("http://127.0.0.1:8000"), "http://127.0.0.1:8000");
  assert.equal(originOf("data:text/html,x"), null);
  assert.equal(originOf(undefined), null);
});

test("cabeceras fijas: nosniff, Referrer-Policy, Permissions-Policy y X-Frame-Options", () => {
  const map = Object.fromEntries(staticSecurityHeaders({ isProd: false }).map((h) => [h.key, h.value]));

  assert.equal(map["X-Content-Type-Options"], "nosniff");
  assert.equal(map["Referrer-Policy"], "strict-origin-when-cross-origin");
  assert.equal(map["X-Frame-Options"], "DENY");

  for (const capability of ["camera", "microphone", "geolocation", "payment", "usb", "bluetooth"]) {
    assert.ok(map["Permissions-Policy"].includes(`${capability}=()`), capability);
  }

  assert.ok(!("Strict-Transport-Security" in map), "sin HSTS fuera de produccion");
});

test("HSTS solo en produccion, sin includeSubDomains ni preload", () => {
  const map = Object.fromEntries(staticSecurityHeaders({ isProd: true }).map((h) => [h.key, h.value]));

  assert.equal(map["Strict-Transport-Security"], `max-age=${HSTS_MAX_AGE_SECONDS}`);
  assert.ok(!/includeSubDomains|preload/i.test(map["Strict-Transport-Security"]));
  assert.equal(HSTS_MAX_AGE_SECONDS, 604800, "HSTS de 7 días (decisión vigente)");
});

test("Next no anuncia X-Powered-By", () => {
  const config = readFileSync(join(ROOT, "next.config.ts"), "utf8");

  assert.match(config, /poweredByHeader:\s*false/);
});

test("Referrer-Policy conserva el referrer de origen que exige la API key de A-13", () => {
  const value = staticSecurityHeaders({ isProd: true }).find((h) => h.key === "Referrer-Policy").value;

  // 'no-referrer' o 'same-origin' romperian la restriccion por referrer de la key de Firebase.
  assert.ok(["strict-origin-when-cross-origin", "strict-origin", "origin", "origin-when-cross-origin"].includes(value));
});

// --- Guardias sobre el codigo fuente ---------------------------------------------------------

function sourceFiles(dir, extensions) {
  const found = [];

  for (const name of readdirSync(dir)) {
    const path = join(dir, name);

    if (statSync(path).isDirectory()) {
      if (!["node_modules", ".next", "tests"].includes(name)) found.push(...sourceFiles(path, extensions));
    } else if (extensions.some((e) => name.endsWith(e))) {
      found.push(path);
    }
  }

  return found;
}

test("la cabecera CSP se escribe en un solo lugar: src/proxy.ts (el valor lo arma src/lib/csp.ts)", () => {
  const files = [...sourceFiles(join(ROOT, "src"), [".ts", ".tsx"]), join(ROOT, "next.config.ts")];
  // Solo cuenta el literal de cadena (los comentarios no).
  const definers = files
    .filter((f) => /["']Content-Security-Policy["']/i.test(readFileSync(f, "utf8")))
    .map((f) => f.slice(ROOT.length + 1).replaceAll("\\", "/"))
    .sort();

  assert.deepEqual(definers, ["src/proxy.ts"]);
});

test("sin <meta http-equiv=Content-Security-Policy> (la CSP va por cabecera HTTP)", () => {
  for (const file of sourceFiles(join(ROOT, "src"), [".ts", ".tsx"])) {
    assert.ok(!/http-equiv\s*=\s*["']Content-Security-Policy/i.test(readFileSync(file, "utf8")), file);
  }
});

test("las cabeceras fijas solo se definen en csp.ts (next.config.ts las importa)", () => {
  const config = readFileSync(join(ROOT, "next.config.ts"), "utf8");

  for (const name of ["X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy", "Permissions-Policy", "Strict-Transport-Security"]) {
    assert.ok(!config.includes(name), `${name} duplicado en next.config.ts`);
  }

  assert.ok(config.includes("staticSecurityHeaders"));
});

test("el layout raiz fuerza renderizado dinamico (necesario para el nonce)", () => {
  assert.match(readFileSync(join(ROOT, "src/app/layout.tsx"), "utf8"), /export const dynamic = "force-dynamic"/);
});
