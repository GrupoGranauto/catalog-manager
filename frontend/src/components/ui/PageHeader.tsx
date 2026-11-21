import type { ReactNode } from "react";

interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  // Acciones de la página: la principal va al final (una por cabecera).
  actions?: ReactNode;
  leading?: ReactNode;
  // Estado del objeto (insignias junto al título): Activo, tipo, vigencia...
  status?: ReactNode;
  // Datos de contexto en una línea (tabla, número de registros...): ver PageMeta.
  meta?: ReactNode;
  // Navegación contextual bajo la cabecera (SubNav). Con ella, el filete inferior lo dibuja la propia navegación.
  nav?: ReactNode;
}

// Cabecera estándar de página (plana): título con su estado, descripción, datos de contexto y acciones, cerrada por un filete. Las migas de pan viven en la Topbar del shell.
export default function PageHeader({
  title,
  description,
  actions,
  leading,
  status,
  meta,
  nav,
}: PageHeaderProps) {
  return (
    <header className={nav ? "space-y-4" : "space-y-4 border-b border-line pb-5"}>
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-4">
        <div className="flex min-w-0 flex-1 basis-72 items-center gap-4">
          {leading}

          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <h1 className="text-xl font-semibold tracking-tight text-ink sm:text-2xl">
                {title}
              </h1>

              {status}
            </div>

            {description && (
              <div className="mt-1 text-sm text-secondary">{description}</div>
            )}
          </div>
        </div>

        {actions && (
          <div className="flex flex-wrap items-center gap-2">{actions}</div>
        )}
      </div>

      {meta}

      {nav}
    </header>
  );
}
