// Acceso a los planes (`npm test`): pestaña «Planes» de la organización, solo con `plans` (función activada y al menos un plan visible), y su lista con «Abrir».
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { loadTsx } from "./helpers/loadTsx.mjs";

const { OrganizationTabsProvider, OrganizationTabList } = await loadTsx("@/components/OrganizationTabs");
const { default: PlanList } = await loadTsx("@/components/objectives/PlanList");

const tabs = (props) => renderToStaticMarkup(createElement(OrganizationTabsProvider, props, createElement(OrganizationTabList)));

test("la pestaña «Planes» solo se dibuja cuando hay planes que mostrar", () => {
  assert.doesNotMatch(tabs({}), /Planes/);
  assert.doesNotMatch(tabs({ plans: false }), /Planes/);
  assert.match(tabs({ plans: true }), /id="org-tab-plans"[^>]*aria-controls="org-panel-plans"[^>]*>Planes</);
});

test("cada plan se abre desde su nombre y desde «Abrir»", () => {
  const html = renderToStaticMarkup(createElement(PlanList, { organizationId: "o1", plans: [{ plan_id: "p 1", nombre: "Plan de ventas" }] }));

  assert.equal(html.split('href="/organizations/o1/objective-plans/p%201"').length - 1, 2);
  assert.match(html, /aria-label="Abrir Plan de ventas"/);
});

test("la página no pide planes con la función apagada y un fallo solo oculta la pestaña", () => {
  const page = readFileSync(new URL("../src/app/organizations/[organizationId]/page.tsx", import.meta.url), "utf8");

  assert.match(page, /plansUiEnabled\(\) \? getObjectivePlans\(organizationId\)\.catch\(\(\) => \[\]\) : \[\]/);
  assert.match(page, /<OrganizationTabsProvider plans=\{plans\.length > 0\}>/);
});
