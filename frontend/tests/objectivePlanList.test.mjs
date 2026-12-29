// Acceso a objetivos (`npm test`): una sola pestaña «Objetivos», solo con `plans` (función activada y al menos un plan visible).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

const { OrganizationTabsProvider, OrganizationTabList } = await loadTsx("@/components/OrganizationTabs");
const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

const tabs = (props) => renderToStaticMarkup(createElement(OrganizationTabsProvider, props, createElement(OrganizationTabList)));

test("«Objetivos» solo se dibuja cuando hay planes, y «Planes» ya no es una pestaña", () => {
  assert.doesNotMatch(tabs({}), /Objetivos/);
  assert.match(tabs({ plans: true }), /id="org-tab-objectives"[^>]*aria-controls="org-panel-objectives"[^>]*>Objetivos</);
  assert.doesNotMatch(tabs({ plans: true }), />Planes</);
});

test("los enlaces anteriores (?tab=plans) llegan a la sección unificada y el menú tiene un solo acceso", () => {
  assert.match(source("components/OrganizationTabs.tsx"), /param === "plans" \? "objectives" : param/);

  const sidebar = source("components/shell/Sidebar.tsx");

  assert.doesNotMatch(sidebar, /label: "Planes"/);
  assert.equal(sidebar.split('label: "Objetivos"').length - 1, 1);
});

test("la página no pide planes con la función apagada y un fallo solo oculta la pestaña", () => {
  const page = source("app/organizations/[organizationId]/page.tsx");

  assert.match(page, /plansUiEnabled\(\) \? getObjectivePlans\(organizationId\)\.catch\(\(\) => \[\]\) : \[\]/);
  assert.match(page, /<OrganizationTabsProvider plans=\{plans\.length > 0\}>/);
});
