import type { ReactNode } from "react";

import Card from "@/components/ui/Card";

interface SectionCardProps {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  // Sin relleno y dentro de un recuadro: para tablas que ocupan todo el ancho.
  flush?: boolean;
  // `split` (por omisión): sección plana de dos columnas (título y explicación a la izquierda, contenido a la derecha), separada de la anterior por un filete; en pantallas angostas se apila.
  // `stack`: sección plana de una columna (título arriba y contenido debajo), para páginas de ancho completo.
  layout?: "split" | "stack";
}

// Sección de una página o formulario. Es plana (sin recuadro): agrupa por contexto con tipografía y filetes, y solo `flush` conserva el recuadro (tablas).
export default function SectionCard({
  title,
  description,
  actions,
  children,
  className = "",
  flush = false,
  layout = "split",
}: SectionCardProps) {
  if (flush) {
    return (
      <Card padded={false} className={`overflow-hidden ${className}`.trim()}>
        <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div>
            <h2 className="text-base font-semibold text-ink">{title}</h2>

            {description && (
              <p className="mt-1 text-sm text-secondary">{description}</p>
            )}
          </div>

          {actions}
        </div>

        {children}
      </Card>
    );
  }

  if (layout === "stack") {
    return (
      <section className={`space-y-4 ${className}`.trim()}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-ink">{title}</h2>

            {description && (
              <p className="mt-1 text-sm text-secondary">{description}</p>
            )}
          </div>

          {actions}
        </div>

        <div>{children}</div>
      </section>
    );
  }

  return (
    <section
      className={`grid gap-x-10 gap-y-4 border-t border-line pt-6 first:border-t-0 first:pt-0 lg:grid-cols-[15rem_minmax(0,1fr)] ${className}`.trim()}
    >
      <div className="space-y-1">
        <h2 className="text-base font-semibold text-ink">{title}</h2>

        {description && (
          <p className="text-sm text-secondary">{description}</p>
        )}

        {actions && <div className="pt-2">{actions}</div>}
      </div>

      <div className="min-w-0">{children}</div>
    </section>
  );
}
