import type { ReactNode } from "react";

import PageBreadcrumb from "@/components/shell/PageBreadcrumb";

interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  // Acciones de la página: la principal va al final (una por cabecera, máximo 3).
  actions?: ReactNode;
  leading?: ReactNode;
  // Estado del objeto (insignias junto al título): Activo, tipo, vigencia...
  status?: ReactNode;
  // Datos de contexto en una línea (tabla, número de registros...): ver PageMeta.
  meta?: ReactNode;
  // Navegación contextual bajo la cabecera (Tabs/SubNav). Es parte de la cabecera: su propia línea base cierra el conjunto.
  nav?: ReactNode;
  // Migas de pan: por omisión las resuelve la ruta (solo desde el segundo nivel). `null` las omite.
  breadcrumb?: ReactNode;
}

// Cabecera estándar de página (AI DS Page Header): migas arriba (13 px), título `ai-h1` (28 px; 24 px en móvil), descripción de 16 px y acciones a la derecha alineadas a la base; sin
// filete propio. La separación con el contenido (24 px) la da el contenedor de la página. `leading` (logo o avatar de la organización) es una excepción local al sistema.
export default function PageHeader({
  title,
  description,
  actions,
  leading,
  status,
  meta,
  nav,
  breadcrumb = <PageBreadcrumb />,
}: PageHeaderProps) {
  return (
    <header className="space-y-4">
      <div>
        {breadcrumb}

        <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
          <div className="flex min-w-0 flex-1 basis-72 items-center gap-4">
            {leading}

            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                <h1 className="text-2xl font-semibold tracking-[-0.01em] text-ink md:text-ai-h1">
                  {title}
                </h1>

                {status}
              </div>

              {description && (
                <div className="mt-1 text-base text-secondary">{description}</div>
              )}
            </div>
          </div>

          {actions && (
            <div className="flex w-full flex-wrap items-center gap-2 md:w-auto">{actions}</div>
          )}
        </div>
      </div>

      {meta}

      {nav}
    </header>
  );
}
