"use client";

import { ChevronDown, Library } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";

import LinkPendingHint from "@/components/ui/LinkPendingHint";
import { catalogHref, shouldAutoExpandCatalogs, type SidebarCatalog } from "@/lib/sidebarMenu";

// Grupo «Catálogos» del menú lateral: la fila principal conserva su ruta de siempre y el chevron solo despliega la lista de catálogos (los mismos que muestra la página de la organización).
// Presentación únicamente: no decide permisos ni pide datos.
export default function SidebarCatalogsMenu({
  organizationId,
  href,
  active,
  catalogs,
  activeCatalogId,
  collapsed,
  onNavigate,
}: {
  organizationId: string;
  href: string;
  active: boolean;
  catalogs: SidebarCatalog[];
  activeCatalogId: string | null;
  collapsed: boolean;
  onNavigate?: () => void;
}) {
  const listId = useId();
  // Lista visible desde el inicio; el chevron la oculta.
  const [open, setOpen] = useState(true);
  const [seenCatalogId, setSeenCatalogId] = useState<string | null>(null);

  // Entrar a la ruta de un catálogo despliega el grupo (solo navegación; sin llamadas).
  if (activeCatalogId !== seenCatalogId) {
    setSeenCatalogId(activeCatalogId);

    if (shouldAutoExpandCatalogs(activeCatalogId)) {
      setOpen(true);
    }
  }

  const hasChildren = catalogs.length > 0;
  const expanded = open && hasChildren && !collapsed;
  const sectionActive = active || activeCatalogId !== null;

  if (collapsed) {
    return (
      <Link
        href={href}
        onClick={onNavigate}
        aria-label="Catálogos"
        data-tooltip="Catálogos" data-tooltip-side="right"
        aria-current={active ? "page" : undefined}
        className={`relative flex items-center justify-center rounded-md py-2.5 transition-colors duration-100 ${
          active
            ? "bg-sidebar-active text-sidebar-active-fg before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-[3px] before:rounded-full before:bg-accent"
            : "text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg"
        }`}
      >
        <Library className="h-5 w-5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
        <LinkPendingHint className="absolute left-0.5 top-1/2 -translate-y-1/2" />
      </Link>
    );
  }

  return (
    <div>
      <div
        className={`relative flex items-center rounded-md transition-colors duration-100 ${
          active
            ? "bg-sidebar-active text-sidebar-active-fg before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-[3px] before:rounded-full before:bg-accent"
            : sectionActive
              ? "text-sidebar-fg hover:bg-sidebar-hover"
              : "text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg"
        }`}
      >
        <Link
          href={href}
          onClick={onNavigate}
          aria-current={active ? "page" : undefined}
          className="flex min-w-0 flex-1 items-center gap-3 px-3 py-2.5 text-sm font-medium"
        >
          <Library className="h-5 w-5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
          <span className="truncate">Catálogos</span>
          <LinkPendingHint className="ml-auto" />
        </Link>

        {hasChildren && (
          <button
            type="button"
            onClick={() => setOpen((value) => !value)}
            aria-expanded={expanded}
            aria-controls={listId}
            aria-label={expanded ? "Ocultar catálogos" : "Mostrar catálogos"}
            data-tooltip={expanded ? "Ocultar catálogos" : "Mostrar catálogos"}
            className="mr-1.5 rounded-md p-1.5 text-sidebar-muted transition hover:bg-sidebar-hover hover:text-sidebar-fg"
          >
            <ChevronDown
              className={`h-4 w-4 transition-transform duration-200 ${expanded ? "rotate-180" : ""}`}
              aria-hidden="true"
            />
          </button>
        )}
      </div>

      {hasChildren && (
        <div
          id={listId}
          inert={!expanded}
          className={`grid transition-[grid-template-rows,opacity] duration-200 ease-in-out ${
            expanded ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0"
          }`}
        >
          <ul className="min-h-0 space-y-0.5 overflow-hidden">
            {catalogs.map((catalog) => {
              const current = catalog.catalogo_id === activeCatalogId;

              return (
                <li key={catalog.catalogo_id} className="first:mt-1">
                  <Link
                    href={catalogHref(organizationId, catalog.catalogo_id)}
                    onClick={onNavigate}
                    aria-current={current ? "true" : undefined}
                    data-tooltip={catalog.nombre}
                    className={`relative block rounded-md py-1.5 pl-10 pr-3 text-[13px] transition ${
                      current
                        ? "bg-sidebar-active font-medium text-sidebar-active-fg"
                        : "text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg"
                    }`}
                  >
                    {/* El nombre se recorta en su propia caja y la pista de carga va en el margen izquierdo: no baja de linea, no hace mas alta la fila ni quita ancho al nombre (en tactil se ve completo). */}
                    <span className="block truncate">{catalog.nombre}</span>
                    <LinkPendingHint className="absolute left-3.5 top-1/2 -translate-y-1/2" />
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
