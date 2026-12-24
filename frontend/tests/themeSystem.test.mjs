// Tema claro/oscuro/sistema: resolucion, arranque y separacion por persona en el mismo navegador.
import assert from "node:assert/strict";
import { test } from "node:test";

import { PREFERENCE_ATTRIBUTE, THEME_BOOTSTRAP_SCRIPT, THEME_KEY, applyTheme, initialPreference, resolveTheme, userThemeKey } from "../src/lib/theme.ts";

const memory = () => {
  const data = new Map();
  return { data, getItem: (key) => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) };
};
const root = () => {
  const attributes = {};
  return { attributes, setAttribute: (name, value) => (attributes[name] = value) };
};

test("Sistema sigue al sistema operativo; claro y oscuro no", () => {
  assert.equal(resolveTheme("system", true), "dark");
  assert.equal(resolveTheme("system", false), "light");
  assert.equal(resolveTheme("light", true), "light");
  assert.equal(resolveTheme("dark", false), "dark");
});

test("cada persona guarda la suya y no hereda la de otra", () => {
  const storage = memory();

  applyTheme("dark", { root: root(), storage, notify: () => {}, userId: "a" });

  assert.equal(storage.getItem(userThemeKey("a")), "dark");
  assert.equal(storage.getItem(userThemeKey("b")), null);
  assert.equal(initialPreference(storage.getItem(userThemeKey("a")), true, "light"), "dark");
  assert.equal(initialPreference(null, true, "dark"), "light");
});

test("la preferencia anterior de un navegador pasa a la primera persona que entra", () => {
  assert.equal(initialPreference(null, false, "dark"), "dark");
});

test("el arranque aplica la preferencia antes de pintar", () => {
  for (const [saved, prefersDark, expected] of [["system", true, "dark"], ["system", false, "light"], ["dark", false, "dark"], [null, true, "light"]]) {
    const element = root();

    new Function("localStorage", "window", "document", THEME_BOOTSTRAP_SCRIPT)(
      { getItem: (key) => (key === THEME_KEY ? saved : null) },
      { matchMedia: () => ({ matches: prefersDark }) },
      { documentElement: element },
    );

    assert.equal(element.attributes["data-theme"], expected, `${saved} ${prefersDark}`);
    assert.equal(element.attributes[PREFERENCE_ATTRIBUTE], saved ?? "light");
  }
});
