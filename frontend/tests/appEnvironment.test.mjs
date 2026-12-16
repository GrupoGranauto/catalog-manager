// A-21: validacion de entorno del frontend (modulo puro; `npm test`).
import assert from "node:assert/strict";
import { test } from "node:test";

import { assertAppEnvironment, checkAppEnvironment } from "../src/lib/appEnvironment.ts";

const PROD = { NEXT_PUBLIC_APP_ENV: "production", NEXT_PUBLIC_API_URL: "https://api.example.com" };
const DEV = { NEXT_PUBLIC_APP_ENV: "development", NEXT_PUBLIC_API_URL: "http://127.0.0.1:8000" };

test("development con backend local es valido", () => {
  assert.deepEqual(checkAppEnvironment(DEV), []);
});

test("production con backend https remoto es valido", () => {
  assert.deepEqual(checkAppEnvironment(PROD), []);
});

test("sin NEXT_PUBLIC_APP_ENV y backend local se asume development, nunca production", () => {
  assert.deepEqual(checkAppEnvironment({ NEXT_PUBLIC_API_URL: "http://localhost:8000" }), []);
});

test("sin NEXT_PUBLIC_APP_ENV y backend remoto es un error (no se asume production)", () => {
  const problems = checkAppEnvironment({ NEXT_PUBLIC_API_URL: "https://api.example.com" });
  assert.ok(problems.some((p) => p.includes("obligatorio")));
});

test("development apuntando a un backend remoto (p. ej. PROD) falla", () => {
  const problems = checkAppEnvironment({ ...DEV, NEXT_PUBLIC_API_URL: "https://api.example.com" });
  assert.ok(problems.some((p) => p.includes("development no puede apuntar")));
});

test("production apuntando a localhost o http falla", () => {
  assert.ok(checkAppEnvironment({ ...PROD, NEXT_PUBLIC_API_URL: "http://localhost:8000" }).length >= 2);
  assert.ok(checkAppEnvironment({ ...PROD, NEXT_PUBLIC_API_URL: "http://api.example.com" }).some((p) => p.includes("https")));
});

test("un entorno desconocido o una URL invalida fallan", () => {
  assert.ok(checkAppEnvironment({ ...DEV, NEXT_PUBLIC_APP_ENV: "prod" }).length > 0);
  assert.ok(checkAppEnvironment({ NEXT_PUBLIC_APP_ENV: "production", NEXT_PUBLIC_API_URL: "no-es-url" }).length > 0);
  assert.ok(checkAppEnvironment({}).length > 0);
});

test("authDomain debe corresponder al projectId de Firebase", () => {
  const ok = { ...DEV, NEXT_PUBLIC_FIREBASE_PROJECT_ID: "proj", NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: "proj.firebaseapp.com" };
  assert.deepEqual(checkAppEnvironment(ok), []);
  assert.ok(checkAppEnvironment({ ...ok, NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: "otro.firebaseapp.com" }).length > 0);
});

test("assertAppEnvironment lanza con la lista de problemas", () => {
  assert.throws(() => assertAppEnvironment({ ...DEV, NEXT_PUBLIC_API_URL: "https://api.example.com" }), /no valida/);
  assert.doesNotThrow(() => assertAppEnvironment(DEV));
});

test("production nunca usa el proyecto Firebase de QA; development si", () => {
  const qa = { NEXT_PUBLIC_FIREBASE_PROJECT_ID: "catalog-manager-qa-x1", NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: "catalog-manager-qa-x1.firebaseapp.com" };

  assert.deepEqual(checkAppEnvironment({ ...qa, NEXT_PUBLIC_APP_ENV: "development", NEXT_PUBLIC_API_URL: "http://127.0.0.1:8000" }), []);
  assert.match(checkAppEnvironment({ ...qa, NEXT_PUBLIC_APP_ENV: "production", NEXT_PUBLIC_API_URL: "https://api.example.com" }).join(), /Firebase de QA/);
});
