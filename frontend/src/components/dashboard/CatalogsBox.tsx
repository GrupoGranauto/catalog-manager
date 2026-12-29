import { ChevronRight, Database, Library, Plus } from "lucide-react";
import Link from "next/link";

import Can from "@/components/Can";
import DeactivateCatalogButton from "@/components/DeactivateCatalogButton";
import QuickExportButton from "@/components/QuickExportButton";
import RefreshingFavoriteStar from "@/components/dashboard/RefreshingFavoriteStar";
import Badge from "@/components/ui/Badge";
import EmptyState from "@/components/ui/EmptyState";
import { RowActionButtons } from "@/components/ui/RowActionsMenu";
import { btnRowPrimary, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { catalogsToShow, SUMMARY_CATALOG_LIMIT } from "@/lib/dashboard";
import { newRecordHref } from "@/lib/returnTo";
import type { Catalog } from "@/types/catalog";

// Recuadro del resumen de organizacion: los primeros cinco catalogos disponibles, en el orden del listado y con las mismas acciones (favorito, abrir, nuevo registro, exportacion rapida y menu).
// Es solo una vista: los catalogos y los permisos los entrega el listado de siempre (`puede_capturar`, `Can`); el total sale de ese mismo listado.
export default function CatalogsBox({
  organizationId,
  catalogs,
  total,
  favoriteIds,
  favoritesAvailable,
}: {
  organizationId: string;
  catalogs: Catalog[];
  total: number;
  favoriteIds: ReadonlySet<string>;
  favoritesAvailable: boolean;
}) {
  const shown = catalogsToShow(catalogs);
  const allHref = `/organizations/${organizationId}`;
  const origin = `/organizations/${organizationId}/dashboard`;

  return (
    <section aria-labelledby="summary-catalogs" className="overflow-hidden rounded-lg border border-line bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-3">
        <div className="min-w-0">
          <h2 id="summary-catalogs" className="text-base font-semibold text-ink">
            Catálogos disponibles <Badge tone="primary">{total.toLocaleString("es-MX")}</Badge>
          </h2>

          <p className="mt-0.5 text-xs text-muted">
            {total > SUMMARY_CATALOG_LIMIT ? `Primeros ${SUMMARY_CATALOG_LIMIT} del listado de tu organización.` : "Listado de tu organización."}
          </p>
        </div>

        <Link href={allHref} className={`${btnSecondary} ${btnSmall}`}>
          Ver todos los catálogos
          <ChevronRight className="h-4 w-4" aria-hidden="true" />
        </Link>
      </div>

      {shown.length === 0 ? (
        <div className="border-t border-line">
          <EmptyState icon={Library} title="Esta organización todavía no tiene catálogos" description="Cuando tenga catálogos disponibles aparecerán aquí." />
        </div>
      ) : (
        <ul className="divide-y divide-line border-t border-line">
          {shown.map((catalog) => {
            const href = `/organizations/${organizationId}/catalogs/${catalog.catalogo_id}`;

            return (
              <li key={catalog.catalogo_id} className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5">
                <Link href={href} className="group flex min-w-0 flex-1 basis-56 items-center gap-3">
                  <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary-soft text-primary">
                    <Database className="h-[18px] w-[18px]" aria-hidden="true" />
                  </span>

                  <span className="min-w-0">
                    <span className="block truncate font-medium text-ink group-hover:text-primary">{catalog.nombre}</span>
                    <span className="block truncate text-xs text-muted">{catalog.descripcion || "Sin descripción"}</span>
                  </span>
                </Link>

                <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                  <Badge tone={catalog.permite_imagenes ? "primary" : "neutral"}>{catalog.permite_imagenes ? "Permite imágenes" : "Sin imágenes"}</Badge>
                </Can>

                <div className="ml-auto flex shrink-0 items-center gap-2">
                  {favoritesAvailable && (
                    <RefreshingFavoriteStar organizationId={organizationId} catalogId={catalog.catalogo_id} catalogName={catalog.nombre} initial={favoriteIds.has(catalog.catalogo_id)} />
                  )}

                  <Link href={href} aria-label={`Abrir ${catalog.nombre}`} className={btnRowPrimary}>
                    <span className="hidden lg:inline">Abrir</span>
                    <ChevronRight className="h-4 w-4" aria-hidden="true" />
                  </Link>

                  <Can organizationId={organizationId} capability="WRITE_RECORDS">
                    {catalog.puede_capturar === true && (
                      <Link href={newRecordHref(organizationId, catalog.catalogo_id, origin)} aria-label={`Nuevo registro en ${catalog.nombre}`} data-tooltip="Nuevo registro" className={btnRowPrimary}>
                        <Plus className="h-4 w-4" aria-hidden="true" />
                      </Link>
                    )}
                  </Can>

                  <QuickExportButton catalogId={catalog.catalogo_id} catalogName={catalog.nombre} />

                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <RowActionButtons label={`Acciones de ${catalog.nombre}`}>
                      <DeactivateCatalogButton catalogId={catalog.catalogo_id} asMenuItem />
                    </RowActionButtons>
                  </Can>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
