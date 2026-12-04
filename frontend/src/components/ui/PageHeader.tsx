import type { ReactNode } from "react";

import PageBreadcrumb from "@/components/shell/PageBreadcrumb";
import PageTitleBar from "@/components/shell/PageTitleBar";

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

// Cabecera estándar de página — ENCABEZADO COMPACTO GLOBAL (2026-12-04, actualiza la decisión de la Fase 2 del AI DS): migas, título (único h1), estado y descripción breve se dibujan
// en la barra superior de 64 px (PageTitleBar). En el contenido solo queda lo que no cabe ahí, sin repetir el título: una fila con `leading` (logo de la organización, excepción local)
// y `meta` a la izquierda y las acciones a la derecha, y debajo la navegación contextual. En móvil el estado y la descripción se muestran aquí (la barra solo lleva ruta y título);
// una descripción que no es texto simple se muestra siempre aquí. Sin ningún contenido no se dibuja nada. La separación con el contenido (24 px) la da el contenedor de la página.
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
  const textDescription = typeof description === "string";
  const hasRow = Boolean(leading || meta || actions);

  return (
    <>
      <PageTitleBar title={title} status={status} description={description} breadcrumb={breadcrumb} />

      {(status || description || hasRow || nav) && (
        <div className="space-y-3">
          {status && <div className="flex flex-wrap items-center gap-1.5 sm:hidden">{status}</div>}

          {description && (
            <div className={`text-sm text-secondary ${textDescription ? "xl:hidden" : ""}`}>{description}</div>
          )}

          {hasRow && (
            <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
              <div className="flex min-w-0 flex-1 basis-72 items-center gap-4">
                {leading}
                {meta}
              </div>

              {actions && (
                <div className="flex w-full flex-wrap items-center gap-2 md:w-auto">{actions}</div>
              )}
            </div>
          )}

          {nav}
        </div>
      )}
    </>
  );
}
