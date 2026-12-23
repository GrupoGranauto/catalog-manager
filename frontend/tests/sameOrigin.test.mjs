import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { isSameOriginRequest } from "../src/lib/sameOrigin.ts";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const SITE = "catalogo.apps.autoinsights.mx";
const headers = (values) => new Headers(values);

test("acepta la petición del propio sitio", () => {
  assert.ok(isSameOriginRequest(headers({ host: SITE, origin: `https://${SITE}`, "sec-fetch-site": "same-origin" })));
});

test("usa X-Forwarded-Host cuando el proxy cambia Host", () => {
  assert.ok(isSameOriginRequest(headers({ host: "0.0.0.0:8080", "x-forwarded-host": SITE, origin: `https://${SITE}` })));
});

test("rechaza otro sitio aunque Sec-Fetch-Site falte", () => {
  assert.ok(!isSameOriginRequest(headers({ host: SITE, origin: "https://atacante.example" })));
});

test("el puerto por omisión en Host no rechaza el login", () => {
  assert.ok(isSameOriginRequest(headers({ host: `${SITE}:443`, origin: `https://${SITE}`, "sec-fetch-site": "same-origin" })));
  assert.ok(!isSameOriginRequest(headers({ host: `${SITE}:8443`, origin: `https://${SITE}` })));
});

test("rechaza Origin http cuando el proxy anuncia https", () => {
  assert.ok(!isSameOriginRequest(headers({ host: SITE, "x-forwarded-proto": "https", origin: `http://${SITE}` })));
  assert.ok(isSameOriginRequest(headers({ host: SITE, "x-forwarded-proto": "https", origin: `https://${SITE}` })));
  assert.ok(isSameOriginRequest(headers({ host: SITE, "x-forwarded-proto": "http", origin: `https://${SITE}` })));
});

test("rechaza cross-site y same-site", () => {
  for (const site of ["cross-site", "same-site", "none"]) {
    assert.ok(!isSameOriginRequest(headers({ host: SITE, origin: `https://${SITE}`, "sec-fetch-site": site })), site);
  }
});

test("rechaza sin Origin, Origin null o inválido", () => {
  for (const origin of [undefined, "null", "no es url"]) {
    const values = { host: SITE };
    if (origin) values.origin = origin;
    assert.ok(!isSameOriginRequest(headers(values)), String(origin));
  }
});

test("rechaza un subdominio hermano", () => {
  assert.ok(!isSameOriginRequest(headers({ host: SITE, origin: "https://otro.apps.autoinsights.mx" })));
});

test("/api/session revisa el origen en POST y DELETE", () => {
  const route = readFileSync(join(ROOT, "src/app/api/session/route.ts"), "utf8");

  assert.equal(route.match(/isSameOriginRequest\(request\.headers\)/g)?.length, 2);
  assert.match(route, /export async function DELETE\(request: NextRequest\)/);
});
