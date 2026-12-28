// Las variables NEXT_PUBLIC_* se incrustan al compilar y Railway/Docker solo las entregan al `next build` si el Dockerfile las declara con ARG y las
// propaga con ENV. Si falta el ARG el bundle conserva la lectura en runtime y los campos calculados quedan desactivados en silencio.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const dockerfile = readFileSync(fileURLToPath(new URL("../Dockerfile", import.meta.url)), "utf8");

// Toda variable NEXT_PUBLIC_* que el codigo lee y que el build necesita.
const BUILD_VARIABLES = ["NEXT_PUBLIC_API_URL", "NEXT_PUBLIC_APP_ENV", "NEXT_PUBLIC_CALCULATED_FIELDS_ENABLED", "NEXT_PUBLIC_AUTH_METHODS", "NEXT_PUBLIC_OBJECTIVE_PLANS_UI"];

for (const name of BUILD_VARIABLES) {
  test(`el Dockerfile declara ARG ${name}`, () => {
    assert.match(dockerfile, new RegExp(`^ARG ${name}\\s*$`, "m"));
  });

  test(`el Dockerfile propaga ${name} con ENV al build`, () => {
    assert.match(dockerfile, new RegExp(`^\\s*(ENV\\s+)?${name}=\\$${name}\\b`, "m"));
  });
}

test("ARG y ENV de los flags estan antes de npm run build", () => {
  const build = dockerfile.indexOf("RUN npm run build");

  assert.ok(build > 0, "falta RUN npm run build");

  for (const name of BUILD_VARIABLES) {
    assert.ok(dockerfile.indexOf(`ARG ${name}`) < build, `ARG ${name} debe ir antes de npm run build`);
    assert.ok(dockerfile.indexOf(`${name}=$${name}`) < build, `ENV ${name} debe ir antes de npm run build`);
  }
});
