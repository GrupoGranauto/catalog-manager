// Emulador de Firebase Auth: solo desarrollo y local; production nunca lo activa.
import assert from "node:assert/strict";
import { test } from "node:test";

import { checkAppEnvironment } from "../src/lib/appEnvironment.ts";
import { authEmulatorUrl, DEMO_FIREBASE_PROJECT } from "../src/lib/authEmulator.ts";
import { buildCsp } from "../src/lib/csp.ts";

const URL_EMU = "http://127.0.0.1:9099";
const DEV = {
  NEXT_PUBLIC_APP_ENV: "development",
  NEXT_PUBLIC_API_URL: "http://127.0.0.1:8000",
  NEXT_PUBLIC_FIREBASE_PROJECT_ID: DEMO_FIREBASE_PROJECT,
  NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: `${DEMO_FIREBASE_PROJECT}.firebaseapp.com`,
  NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL: URL_EMU,
};

test("el SDK solo se conecta al emulador en desarrollo, con el proyecto demo y en este equipo", () => {
  const ok = { nodeEnv: "development", url: URL_EMU, projectId: DEMO_FIREBASE_PROJECT };

  assert.equal(authEmulatorUrl(ok), URL_EMU);
  assert.equal(authEmulatorUrl({ ...ok, nodeEnv: "production" }), null);
  assert.equal(authEmulatorUrl({ ...ok, projectId: "base-maestra-gn" }), null);
  assert.equal(authEmulatorUrl({ ...ok, url: "http://emulador.ejemplo.com:9099" }), null);
  assert.equal(authEmulatorUrl({ ...ok, url: undefined }), null);
});

test("la configuracion del emulador se valida al compilar y production la rechaza", () => {
  assert.deepEqual(checkAppEnvironment(DEV), []);

  const prod = { ...DEV, NEXT_PUBLIC_APP_ENV: "production", NEXT_PUBLIC_API_URL: "https://api.example.com" };

  assert.match(checkAppEnvironment(prod).join(), /emulador de Firebase solo es valido en development/);

  for (const change of [
    { NEXT_PUBLIC_FIREBASE_PROJECT_ID: "base-maestra-gn", NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN: "base-maestra-gn.firebaseapp.com" },
    { NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL: "http://10.0.0.5:9099" },
    { NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_URL: "" },
  ]) {
    assert.match(checkAppEnvironment({ ...DEV, ...change }).join(), /emulador de Firebase exige/);
  }
});

test("la CSP solo abre el emulador en desarrollo y si es local", () => {
  const base = { nonce: "n", apiUrl: "http://127.0.0.1:8000" };

  assert.match(buildCsp({ ...base, isDev: true, authEmulatorUrl: URL_EMU }), /frame-src http:\/\/127\.0\.0\.1:9099/);
  assert.doesNotMatch(buildCsp({ ...base, isDev: false, authEmulatorUrl: URL_EMU }), /9099/);
  assert.doesNotMatch(buildCsp({ ...base, isDev: true, authEmulatorUrl: "https://otro.example.com" }), /otro\.example/);
});
