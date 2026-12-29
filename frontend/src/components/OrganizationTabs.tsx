"use client";

import { useSearchParams } from "next/navigation";
import { createContext, useContext, type KeyboardEvent, type ReactNode } from "react";

import { tabClass, tabsRowClass, tabsScrollClass } from "@/components/ui/tabs";

// Pestañas de la página de la organización (la pestaña activa vive en `?tab=` para que el menú lateral pueda abrirla: sin rutas nuevas). Forman una unidad con el PageHeader: la lista de pestañas va en su ranura `nav` (una
// sola línea base) y los paneles llegan ya renderizados por el servidor, así que cambiar de pestaña no vuelve a pedir datos; el panel inactivo solo se oculta.
const TABS = [
  { id: "catalogs", label: "Catálogos" },
  // Solo se dibuja cuando el Provider recibe `plans` (función activada y al menos un plan visible).
  { id: "objectives", label: "Objetivos" },
] as const;

export type OrganizationTabId = (typeof TABS)[number]["id"];

interface TabsState {
  active: OrganizationTabId;
  setActive: (id: OrganizationTabId) => void;
  tabs: ReadonlyArray<(typeof TABS)[number]>;
}

const TabsContext = createContext<TabsState | null>(null);

function useTabs(): TabsState {
  const state = useContext(TabsContext);

  if (!state) {
    throw new Error("OrganizationTabList y OrganizationTabPanel deben ir dentro de OrganizationTabsProvider.");
  }

  return state;
}

// Comparte la pestaña activa entre la lista (en el PageHeader) y los paneles. No dibuja nada propio: sus hijos siguen siendo hijos directos del contenedor de la página.
export function OrganizationTabsProvider({ children, plans = false }: { children: ReactNode; plans?: boolean }) {
  const tabs = TABS.filter((tab) => plans || tab.id !== "objectives");
  const param = useSearchParams()?.get("tab");
  const requested = param === "plans" ? "objectives" : param;          // enlaces anteriores a la pestaña «Planes»
  const active: OrganizationTabId = tabs.find((tab) => tab.id === requested)?.id ?? "catalogs";

  // `replaceState` se sincroniza con el router de Next sin volver a pedir datos al servidor.
  const setActive = (id: OrganizationTabId) => window.history.replaceState(null, "", id === "catalogs" ? window.location.pathname : `?tab=${id}`);

  return <TabsContext.Provider value={{ active, setActive, tabs }}>{children}</TabsContext.Provider>;
}

export function OrganizationTabList() {
  const { active, setActive, tabs } = useTabs();

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") {
      return;
    }

    event.preventDefault();

    const next = tabs[(index + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];

    setActive(next.id);
    document.getElementById(`org-tab-${next.id}`)?.focus();
  }

  // Con una sola sección no hay nada que elegir.
  if (tabs.length < 2) {
    return null;
  }

  return (
    <div className={tabsScrollClass}>
      <div role="tablist" aria-label="Secciones de la organización" className={tabsRowClass}>
        {tabs.map((tab, index) => {
          const selected = active === tab.id;

          return (
            <button
              key={tab.id}
              id={`org-tab-${tab.id}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={`org-panel-${tab.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActive(tab.id)}
              onKeyDown={(event) => handleKeyDown(event, index)}
              className={tabClass(selected)}
            >
              {tab.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

// `lazy`: el contenido que pide datos solo se monta con su pestaña activa.
export function OrganizationTabPanel({ id, children, lazy = false }: { id: OrganizationTabId; children: ReactNode; lazy?: boolean }) {
  const { active } = useTabs();

  return (
    <div id={`org-panel-${id}`} role="tabpanel" aria-labelledby={`org-tab-${id}`} hidden={active !== id} className="space-y-6">
      {lazy && active !== id ? null : children}
    </div>
  );
}
