"use client";

import { ChevronDown } from "lucide-react";
import { useId, useState, type ReactNode } from "react";

// Grafica contraible de forma individual. Inicia desplegada; el boton es el propio encabezado (aria-expanded + aria-controls) y el contenido se oculta sin quitarlo del arbol de lectura cuando esta desplegado.
export default function ChartCard({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  const [open, setOpen] = useState(true);
  const panelId = useId();

  return (
    <section className="rounded-lg border border-line bg-surface">
      <h2>
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          aria-expanded={open}
          aria-controls={panelId}
          className="flex w-full items-start justify-between gap-3 rounded-lg px-5 py-4 text-left transition-colors hover:bg-hover"
        >
          <span className="min-w-0">
            <span className="block text-base font-semibold text-ink">{title}</span>
            {description && <span className="mt-1 block text-sm font-normal text-secondary">{description}</span>}
          </span>

          <ChevronDown className={`mt-1 h-4 w-4 shrink-0 text-muted transition-transform ${open ? "rotate-180" : ""}`} aria-hidden="true" />
        </button>
      </h2>

      <div id={panelId} hidden={!open} className="border-t border-line px-5 py-4">
        {children}
      </div>
    </section>
  );
}
