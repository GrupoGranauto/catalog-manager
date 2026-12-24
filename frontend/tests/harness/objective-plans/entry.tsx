// Pagina de evidencia visual: los componentes reales de planes con el doble sintetico. ?vista=grid|config&sesion=ana|beto|pau&escenario=...&tema=dark&periodo=2029-12
import { createRoot } from "react-dom/client";

// Para las pruebas de comportamiento (run.mjs): ?vista=plan|nuevo|catalogo montan las pantallas reales; window.__calls registra lo que se pide al puerto.
// @ts-expect-error -- alias que resuelve build.mjs (el formulario de alta de la base).
import BaseNewCatalogForm from "harness:base-form";

import NewCatalogForm from "@/components/NewCatalogForm";
import { OrganizationTabList, OrganizationTabPanel, OrganizationTabsProvider } from "@/components/OrganizationTabs";
import PlanList from "@/components/objectives/PlanList";
import PlanConfigForm from "@/components/objectives/PlanConfigForm";
import { NewPlan, Plan } from "@/components/objectives/PlanPages";
import PlanWorkspace from "@/components/objectives/PlanWorkspace";
import { PlanApiError } from "@/lib/objectivePlanApi";
import { PEOPLE, SESSIONS, createPlanDouble } from "../../doubles/objectivePlanDouble";

const params = new URLSearchParams(location.search);
const session = params.get("sesion") ?? "ana";
const port = createPlanDouble({ session, scenario: params.get("escenario") ?? "captura" });

type Harness = Window & { __calls: { name: string; args: unknown[] }[]; __fail: Record<string, [string, string, number]>; __port: unknown; __user: unknown };
const harness = window as unknown as Harness;

harness.__calls = [];
harness.__fail = {};

for (const [name, method] of Object.entries(port)) {
  if (typeof method !== "function") continue;

  (port as unknown as Record<string, unknown>)[name] = async (...args: unknown[]) => {
    harness.__calls.push({ name, args: JSON.parse(JSON.stringify(args)) });
    const failure = harness.__fail[name];

    if (failure) {
      delete harness.__fail[name];
      throw new PlanApiError(...failure);
    }

    return (method as (...values: unknown[]) => unknown)(...args);
  };
}

harness.__port = port;
harness.__user = {
  usuario_id: session, nombre: PEOPLE.find((person) => person.id === session)?.label ?? session, is_super_admin: false,
  roles: [{ organizacion_id: "org-demo", rol: SESSIONS[session].history ? "ADMIN" : "EDITOR" }],
};

if (params.get("bandera") === "1") process.env.NEXT_PUBLIC_OBJECTIVE_PLANS_UI = "1";

document.documentElement.dataset.theme = params.get("tema") === "dark" ? "dark" : "light";

function screen() {
  if (params.get("vista") === "plan") {
    return (
      <>
        <a href="otra.html">Salir de la pantalla</a>
        <Plan organizationId="org-demo" planId="plan-demo" />
      </>
    );
  }

  // Pestaña «Planes» de la organización (la página real es de servidor; aquí se montan sus pestañas y la lista con datos inventados).
  if (params.get("vista") === "organizacion") {
    return (
      <OrganizationTabsProvider plans>
        <OrganizationTabList />
        <OrganizationTabPanel id="catalogs">Catálogos de la organización</OrganizationTabPanel>
        <OrganizationTabPanel id="plans">
          <PlanList organizationId="org-demo" plans={[{ plan_id: "plan-demo", nombre: "Plan de ventas demo" }, { plan_id: "plan-2", nombre: "Plan de servicio y refacciones con un nombre largo para la columna" }]} />
        </OrganizationTabPanel>
      </OrganizationTabsProvider>
    );
  }
  if (params.get("vista") === "nuevo") return <NewPlan organizationId="org-demo" />;

  const Form = params.get("base") === "1" ? BaseNewCatalogForm : NewCatalogForm;

  return <Form organizationId="org-demo" />;
}

async function main() {
  if (["plan", "nuevo", "catalogo", "organizacion"].includes(params.get("vista") ?? "")) {
    createRoot(document.getElementById("root")!).render(<main className="mx-auto max-w-5xl space-y-4 px-4 py-4">{screen()}</main>);

    return;
  }

  const plan = params.get("vista") === "config" && params.get("nuevo") !== "1" ? await port.detail("plan-demo") : null;

  createRoot(document.getElementById("root")!).render(
    <main className="mx-auto max-w-5xl space-y-4 px-4 py-4 sm:px-6">
      <h1 className="text-xl font-semibold text-ink">Plan de objetivos · datos sintéticos ({PEOPLE.find((person) => person.id === session)?.label})</h1>
      {params.get("vista") === "config" ? (
        <PlanConfigForm port={port} organizationId="org-demo" userId={session} plan={plan} onSaved={() => {}} />
      ) : (
        <PlanWorkspace port={port} planId="plan-demo" userId={session} canViewHistory={SESSIONS[session].history} personName={(id) => PEOPLE.find((person) => person.id === id)?.label ?? id} />
      )}
    </main>,
  );
}

// Interacciones para capturar estados que solo aparecen al usar la pantalla (?accion=).
async function act(action: string) {
  const wait = (ms = 250) => new Promise((done) => setTimeout(done, ms));
  const button = (label: string) => [...document.querySelectorAll("button")].find((item) => (item.getAttribute("aria-label") ?? item.textContent ?? "").trim().startsWith(label));
  const type = (input: HTMLInputElement, value: string) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const inputs = () => [...document.querySelectorAll<HTMLInputElement>('input[aria-label^="Nuevo valor"]')];

  await wait(600);

  if (action === "celdas") {
    type(inputs()[0], "45");
    type(inputs()[1], "2.5");
  } else if (action === "conflicto") {
    type(inputs()[0], "45");
    await wait();
    button("Guardar borrador")?.click();
    await wait(400);
    button("Revisar versión actual")?.click();
  } else {
    button(action === "historial" ? "Historial de" : "Aprobar anulación de")?.click();
  }
}

void main().then(() => (params.get("accion") ? act(params.get("accion")!) : undefined));
