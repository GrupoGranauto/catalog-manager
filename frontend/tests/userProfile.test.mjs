import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { MSG_INVALID_PHOTO, dataUrlToBlob, lastOrganizationFirst, photoProblem } from "../src/lib/profile.ts";

const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const orgs = [{ organizacion_id: "a" }, { organizacion_id: "b" }, { organizacion_id: "c" }];

test("la ultima organizacion va primero sin perder ni agregar organizaciones", () => {
  assert.deepEqual(lastOrganizationFirst(orgs, "c").map((o) => o.organizacion_id), ["c", "a", "b"]);
  assert.deepEqual(lastOrganizationFirst(orgs, "zzz"), orgs);                                  // sin acceso o fuera de la busqueda: nada cambia
  assert.deepEqual(lastOrganizationFirst(orgs, null), orgs);
});

test("la foto se valida por tipo y tamano antes de leerla", () => {
  assert.equal(photoProblem({ type: "image/png", size: 1024 * 1024 }), null);

  for (const file of [{ type: "image/svg+xml", size: 10 }, { type: "image/png", size: 0 }, { type: "image/png", size: 1024 * 1024 + 1 }, { type: "image/jpeg", size: 10 }]) {
    assert.equal(photoProblem(file), MSG_INVALID_PHOTO);
  }
});

test("solo una vista previa data: PNG se convierte a blob (la CSP no admite data:)", () => {
  assert.equal(dataUrlToBlob("data:image/png;base64,AAAA").type, "image/png");

  for (const bad of ["https://x/y.png", "data:text/html;base64,AAAA", "data:image/jpeg;base64,AAAA", "data:image/svg+xml;base64,AAAA", ""]) {
    assert.equal(dataUrlToBlob(bad), null);
  }
});

test("el perfil propio nunca manda el id de otra persona, no muestra el rol y solo un SUPER_ADMIN cambia puesto, usuario y organizaciones", () => {
  const service = source("services/me.ts");
  const dialog = source("components/shell/ProfileForm.tsx");

  assert.doesNotMatch(service, /usuario_id|\bfetch\(/);
  assert.doesNotMatch(dialog, /id="profile_(role|organizations)"|\.rol\b|label="Rol"/);
  assert.match(dialog, /const canEditAccount = appUser\?\.is_super_admin === true;/);
  assert.match(dialog, /\{canEditAccount \? \([\s\S]*id="profile_username"[\s\S]*id="profile_title"[\s\S]*\) : \(/);
  assert.match(dialog, /const usernameChanged = canEditAccount && /);
  assert.match(dialog, /const puestoChanged = canEditAccount && /);

  for (const label of ["Usuario", "Puesto", "Organizaciones"]) {
    assert.match(dialog, new RegExp(`<ReadOnly label="${label}"`));
  }

  // Correo y telefono solo cambian verificados.
  assert.match(dialog, /changeEmail\(user, email\)/);
  assert.match(dialog, /startPhoneVerification\(user, phone/);
});

test("los metodos alternativos de acceso estan apagados por omision y la CSP de reCAPTCHA solo con telefono", async () => {
  const { parseAuthMethods, toE164 } = await import("../src/lib/authMethods.ts");
  const { buildCsp } = await import("../src/lib/csp.ts");

  assert.deepEqual(parseAuthMethods(undefined), { microsoft: false, password: false, phone: false });
  assert.deepEqual(parseAuthMethods("google, Password,phone"), { microsoft: false, password: true, phone: true });
  assert.equal(toE164("662 123 4567"), "+526621234567");
  assert.equal(toE164("123"), null);
  assert.doesNotMatch(buildCsp({ nonce: "n", isDev: false, authDomain: "x.firebaseapp.com" }), /recaptcha/);
  assert.match(buildCsp({ nonce: "n", isDev: false, authDomain: "x.firebaseapp.com", phoneAuth: true }), /frame-src https:\/\/x\.firebaseapp\.com https:\/\/www\.google\.com\/recaptcha\//);
});

test("el ultimo filtro dura una hora sin uso, es por persona, organizacion y catalogo, y no guarda filas", async () => {
  const { LAST_VIEW_TTL_MS, lastViewKey, readLastView, writeLastView, clearLastView } = await import("../src/lib/lastView.ts");
  const values = new Map();
  const storage = { getItem: (k) => values.get(k) ?? null, setItem: (k, v) => values.set(k, v), removeItem: (k) => values.delete(k) };
  const definition = { search: "abc", filters: [] };
  const key = lastViewKey("u1", "o1", "c1");

  assert.equal(new Set([key, lastViewKey("u2", "o1", "c1"), lastViewKey("u1", "o2", "c1"), lastViewKey("u1", "o1", "c2")]).size, 4);
  writeLastView(storage, key, definition, 1000);
  assert.deepEqual(readLastView(storage, key, 1000 + LAST_VIEW_TTL_MS), { state: "fresh", definition, usedAt: 1000 });
  assert.equal(readLastView(storage, key, 1001 + LAST_VIEW_TTL_MS).state, "expired");
  assert.equal(readLastView(storage, key).state, "none");                                        // lo vencido se borra

  writeLastView(storage, key, definition);
  clearLastView(storage, key);
  assert.equal(readLastView(storage, key).state, "none");
  values.set(key, "no es json");
  assert.equal(readLastView(storage, key).state, "none");
  assert.equal(readLastView(null, key).state, "none");
});

test("recordar la ultima organizacion no navega ni entra sola", () => {
  const code = source("components/shell/RememberOrganization.tsx") + source("lib/useMyProfile.ts") + source("components/OrganizationsGrid.tsx");

  assert.doesNotMatch(code, /router\.(push|replace)|redirect\(|window\.location/);
});
