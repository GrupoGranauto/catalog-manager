// React #441: en producción las pantallas de error no reciben el mensaje del servidor, solo `digest`.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { apiErrorDigest, apiErrorStatus, recordsReadState } from "../src/lib/apiErrorDigest.ts";

const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const OCULTO = "An error occurred in the Server Components render. The specific message is omitted in production builds.";

test("con el mensaje oculto, el estado HTTP se lee del digest", () => {
  for (const status of [404, 429, 500, 503]) {
    assert.equal(apiErrorStatus({ message: OCULTO, digest: apiErrorDigest(status, "a1b2c3d4") }), String(status));
  }
});

test("en desarrollo sigue sirviendo el mensaje, y un digest ajeno no inventa estado", () => {
  assert.equal(apiErrorStatus({ message: "Error API: 429 Too Many Requests" }), "429");
  assert.equal(apiErrorStatus({ message: OCULTO, digest: "1234567890" }), null);
  assert.equal(apiErrorStatus({ message: OCULTO, digest: "NEXT_REDIRECT;replace;/login;307;" }), null);
  assert.equal(apiErrorStatus({}), null);
});

test("apiGet marca el error y las pantallas de error usan el digest y vuelven a pedir los datos", () => {
  assert.match(read("services/api.ts"), /digest: apiErrorDigest\(response\.status/);
  for (const path of ["app/error.tsx", "app/organizations/[organizationId]/error.tsx"]) {
    assert.match(read(path), /apiErrorStatus\(error\)/, path);
  }
  for (const path of ["app/error.tsx", "app/organizations/[organizationId]/error.tsx", "app/global-error.tsx"]) {
    assert.match(read(path), /onClick=\{retry\}/, path);
    assert.doesNotMatch(read(path), /onClick=\{reset\}/, path);
  }
});

const fallo = (status) => Object.assign(new Error(`Error API: ${status} X`), { digest: apiErrorDigest(status, "a1b2c3d4") });

test("registros: solo el 404 es «tabla sin crear» y solo el 409 es «vista desactualizada»", () => {
  assert.equal(recordsReadState(fallo(404)), "tableMissing");
  assert.equal(recordsReadState(fallo(409)), "viewStale");
});

test("registros: un 403, un 429, un 500 o un corte de red no ofrecen crear la tabla", () => {
  for (const status of [400, 403, 429, 500, 502, 503]) {
    assert.equal(recordsReadState(fallo(status)), null);
  }

  assert.equal(recordsReadState(new TypeError("fetch failed")), null);
  assert.equal(recordsReadState("algo"), null);
});
