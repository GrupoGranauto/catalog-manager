import type { ReactNode } from "react";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";

interface LoadingOverlayProps {
  // Proceso en curso, segun el estado REAL de la solicitud. Sin temporizadores.
  active: boolean;
  // Mensaje especifico del proceso ("Creando campos...").
  label: string;
  // Apoyo opcional para procesos que tardan varios segundos.
  description?: string;
  className?: string;
  children: ReactNode;
}

// Envoltura ligera: cubre SOLO el contenido que envuelve (no toda la aplicacion) con el loader institucional y el mensaje del proceso, y lo marca como ocupado. El contenido sigue en
// pantalla debajo; quien lo usa tambien deshabilita sus acciones (el overlay no sustituye a `disabled`). Es solo presentacion: la accesibilidad del estado la da el `role="status"` del loader.
export default function LoadingOverlay({ active, label, description, className = "", children }: LoadingOverlayProps) {
  return (
    <div className={`relative ${className}`.trim()} aria-busy={active || undefined}>
      {children}

      {active && (
        <div className="absolute inset-0 z-10 flex items-center justify-center rounded-lg bg-surface/80 p-4" data-loading-overlay="true">
          <div className="flex max-w-sm flex-col items-center gap-3 rounded-lg border border-line bg-surface px-6 py-5 text-center shadow-sm">
            <AutoInsightsLoader size="lg" label={label} />

            {description && <p className="text-xs text-muted">{description}</p>}
          </div>
        </div>
      )}
    </div>
  );
}
