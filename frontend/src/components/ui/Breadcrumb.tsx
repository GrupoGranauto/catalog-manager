import { ArrowLeft, ChevronRight } from "lucide-react";
import Link from "next/link";

import { parentCrumb, visibleBreadcrumbs, type Crumb } from "@/lib/breadcrumbs";

// Migas de pan del encabezado de página (AI DS Breadcrumb; desde el encabezado compacto global se dibujan en la barra superior): <nav aria-label="Ruta"> con <ol>, 13 px, enlaces a los niveles anteriores y la página actual con aria-current. Solo presentación: la jerarquía
// la resuelve `lib/breadcrumbs`. Desde el segundo nivel; en < 768 px se muestra únicamente «← Nivel anterior» (enlace al nivel padre real) en vez de la cadena completa.
export default function Breadcrumb({ items }: { items: Crumb[] }) {
  const crumbs = visibleBreadcrumbs(items);

  if (crumbs.length === 0) {
    return null;
  }

  const parent = parentCrumb(crumbs);

  return (
    <nav aria-label="Ruta" className="min-w-0 text-[13px] leading-[18px]">
      {parent && (
        <Link
          href={parent.href}
          aria-label={`Nivel anterior: ${parent.label}`}
          className="inline-flex items-center gap-1 rounded text-secondary hover:text-primary hover:underline md:hidden"
        >
          <ArrowLeft className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          Nivel anterior
        </Link>
      )}

      <ol className="hidden min-w-0 flex-wrap items-center gap-1 text-muted md:flex">
        {crumbs.map((crumb, index) => {
          const isLast = index === crumbs.length - 1;

          return (
            <li key={index} className="flex min-w-0 items-center gap-1">
              {index > 0 && <ChevronRight className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />}

              {crumb.href && !isLast ? (
                <Link href={crumb.href} className="max-w-56 truncate rounded text-secondary hover:text-primary hover:underline">
                  {crumb.label}
                </Link>
              ) : (
                <span className="max-w-72 truncate font-medium text-ink" aria-current={isLast ? "page" : undefined} data-tooltip={crumb.label}>
                  {crumb.label}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
