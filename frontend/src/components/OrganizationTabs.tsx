"use client";

import { createContext, useContext, useState, type KeyboardEvent, type ReactNode } from "react";

import { tabClass, tabsRowClass, tabsScrollClass } from "@/components/ui/tabs";

// Pestañas de la página de la organización (solo estado visual del cliente: sin rutas ni parámetros). Forman una unidad con el PageHeader: la lista de pestañas va en su ranura `nav` (una
// sola línea base) y los paneles llegan ya renderizados por el servidor, así que cambiar de pestaña no vuelve a pedir datos; el panel inactivo solo se oculta.
const TABS = [
  { id: "catalogs", label: "Catálogos" },
  { id: "general", label: "Datos generales" },
] as const;

export type OrganizationTabId = (typeof TABS)[number]["id"];

interface TabsState {
  active: OrganizationTabId;
  setActive: (id: OrganizationTabId) => void;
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
export function OrganizationTabsProvider({ children }: { children: ReactNode }) {
  const [active, setActive] = useState<OrganizationTabId>("catalogs");

  return <TabsContext.Provider value={{ active, setActive }}>{children}</TabsContext.Provider>;
}

export function OrganizationTabList() {
  const { active, setActive } = useTabs();

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") {
      return;
    }

    event.preventDefault();

    const next = TABS[(index + (event.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length];

    setActive(next.id);
    document.getElementById(`org-tab-${next.id}`)?.focus();
  }

  return (
    <div className={tabsScrollClass}>
      <div role="tablist" aria-label="Secciones de la organización" className={tabsRowClass}>
        {TABS.map((tab, index) => {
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

export function OrganizationTabPanel({ id, children }: { id: OrganizationTabId; children: ReactNode }) {
  const { active } = useTabs();

  return (
    <div id={`org-panel-${id}`} role="tabpanel" aria-labelledby={`org-tab-${id}`} hidden={active !== id} className="space-y-6">
      {children}
    </div>
  );
}
