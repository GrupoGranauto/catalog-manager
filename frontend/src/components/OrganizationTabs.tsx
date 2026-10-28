"use client";

import { useState, type KeyboardEvent, type ReactNode } from "react";

// Pestañas de la página de la organización (solo estado visual del cliente: sin rutas ni parámetros). Ambos paneles llegan ya renderizados por el servidor,
// así que cambiar de pestaña no vuelve a pedir datos; el panel inactivo solo se oculta.
const TABS = [
  { id: "catalogs", label: "Catálogos" },
  { id: "general", label: "Datos generales" },
] as const;

type TabId = (typeof TABS)[number]["id"];

export default function OrganizationTabs({ catalogs, general }: { catalogs: ReactNode; general: ReactNode }) {
  const [active, setActive] = useState<TabId>("catalogs");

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
    <div className="space-y-6">
      <div role="tablist" aria-label="Secciones de la organización" className="-mx-4 flex gap-6 overflow-x-auto overflow-y-hidden border-b border-line px-4 sm:mx-0 sm:px-0">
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
              className={`-mb-px whitespace-nowrap border-b-2 px-0.5 py-3 text-sm font-medium transition-colors duration-100 ${
                selected ? "border-primary text-primary" : "border-transparent text-muted hover:text-ink"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      <div id="org-panel-catalogs" role="tabpanel" aria-labelledby="org-tab-catalogs" hidden={active !== "catalogs"} className="space-y-6">
        {catalogs}
      </div>

      <div id="org-panel-general" role="tabpanel" aria-labelledby="org-tab-general" hidden={active !== "general"} className="space-y-6">
        {general}
      </div>
    </div>
  );
}
