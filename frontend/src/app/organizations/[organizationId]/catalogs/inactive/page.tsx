import { Archive } from "lucide-react";

import Can from "@/components/Can";
import DeletionRequestControls from "@/components/DeletionRequestControls";
import ReactivateCatalogButton from "@/components/ReactivateCatalogButton";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { RowActionButtons } from "@/components/ui/RowActionsMenu";
import {
  tableClass,
  tbodyClass,
  tdClass,
  tdMutedClass,
  tdWrapClass,
  theadClass,
  thClass,
  trClass,
} from "@/components/ui/table";
import { instantDay } from "@/lib/hermosillo";
import { getCatalogs } from "@/services/catalogs";
import type { Catalog } from "@/types/catalog";

interface InactiveCatalogsPageProps {
  params: Promise<{
    organizationId: string;
  }>;
}

export default async function InactiveCatalogsPage({
  params,
}: InactiveCatalogsPageProps) {
  const { organizationId } = await params;

  const response = await getCatalogs(organizationId, false);

  return (
    <PageContainer>
      <PageHeader
        title="Catálogos inactivos"
        status={<Badge tone="neutral">{response.total === 1 ? "1 inactivo" : `${response.total} inactivos`}</Badge>}
        description="Catálogos desactivados: no se ven en Catálogos, pero sus tablas físicas y datos en BigQuery siguen intactos."
        meta={
          <Can organizationId={organizationId} capability="MANAGE_CATALOG">
            <ul className="space-y-1 text-sm text-muted">
              <li>
                <strong className="font-semibold text-success">Reactivar</strong> devuelve el catálogo a Catálogos de inmediato, sin pedir confirmación.
              </li>

              <li>
                <strong className="font-semibold text-danger">Borrar definitivamente</strong> solo registra una solicitud: la elimina un SUPER_ADMIN distinto de quien la pide.
              </li>
            </ul>
          </Can>
        }
      />

      <Card padded={false} className="overflow-hidden">
        {response.total === 0 ? (
          <EmptyState
            icon={Archive}
            title="No hay catálogos inactivos."
            description="Los catálogos que desactives aparecerán aquí y podrás reactivarlos."
          />
        ) : (
          <>
          {/* Móvil (< 768 px): una tarjeta por catálogo con su estado y sus acciones, sin scroll horizontal. */}
          <ul className="divide-y divide-line md:hidden">
            {response.data.map((catalog: Catalog) => (
              <li key={catalog.catalogo_id} className="space-y-2 p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="font-medium text-ink">{catalog.nombre}</p>

                    <p className="mt-0.5 text-xs text-muted">{catalog.descripcion || "Sin descripción"}</p>
                  </div>

                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <div className="flex shrink-0 items-center gap-2">
                      <ReactivateCatalogButton catalogId={catalog.catalogo_id} listVersion={catalog.fecha_actualizacion ?? ""} />

                      <RowActionButtons label={`Acciones de ${catalog.nombre}`}>
                        <DeletionRequestControls
                          catalogId={catalog.catalogo_id}
                          catalogName={catalog.nombre}
                          borradoSolicitado={Boolean(catalog.borrado_solicitado)}
                          solicitadoPor={catalog.borrado_solicitado_por ?? null}
                          asMenuItem
                        />
                      </RowActionButtons>
                    </div>
                  </Can>
                </div>

                <p className="text-xs text-muted">
                  Última actualización: {catalog.fecha_actualizacion ? instantDay(catalog.fecha_actualizacion) : "—"}
                </p>

                <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                  {catalog.borrado_solicitado ? (
                    <Badge tone="warning">
                      Solicitada
                      {catalog.borrado_solicitado_por ? ` por ${catalog.borrado_solicitado_por}` : ""}
                    </Badge>
                  ) : (
                    <Badge tone="neutral">Sin solicitud</Badge>
                  )}
                </Can>
              </li>
            ))}
          </ul>

          <div className="hidden overflow-x-auto md:block">
            <table className={tableClass} aria-label="Catálogos inactivos">
              <thead className={theadClass}>
                <tr>
                  <th scope="col" className={thClass}>Catálogo</th>
                  {/* Tabla física, solicitud de borrado y acciones son administración del catálogo: solo ADMIN y SUPER_ADMIN. */}
                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <th scope="col" className={thClass}>Tabla</th>
                  </Can>
                  <th scope="col" className={thClass}>Última actualización</th>
                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <th scope="col" className={thClass}>Solicitud de eliminación</th>
                    <th scope="col" className={thClass}>Acciones</th>
                  </Can>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {response.data.map((catalog: Catalog) => (
                  <tr key={catalog.catalogo_id} className={`${trClass} align-top`}>
                    <td className={tdWrapClass}>
                      <p className="font-medium">{catalog.nombre}</p>

                      <p className="mt-0.5 max-w-xs whitespace-normal text-xs text-muted">
                        {catalog.descripcion || "Sin descripción"}
                      </p>
                    </td>

                    <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                      <td className={tdMutedClass}>{catalog.tabla_bigquery}</td>
                    </Can>

                    <td className={tdMutedClass}>
                      {catalog.fecha_actualizacion ? instantDay(catalog.fecha_actualizacion) : "—"}
                    </td>

                    <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <td className={tdClass}>
                      {catalog.borrado_solicitado ? (
                        <Badge tone="warning">
                          Solicitada
                          {catalog.borrado_solicitado_por
                            ? ` por ${catalog.borrado_solicitado_por}`
                            : ""}
                        </Badge>
                      ) : (
                        <Badge tone="neutral">Sin solicitud</Badge>
                      )}
                    </td>

                    <td className={tdWrapClass}>
                      <div className="flex items-center gap-2">
                        {/* Reactivar es la acción directa; la solicitud de borrado (destructiva) va en el menú ⋮, al final. */}
                        <ReactivateCatalogButton
                          catalogId={catalog.catalogo_id}
                          listVersion={catalog.fecha_actualizacion ?? ""}
                        />

                        <RowActionButtons label={`Acciones de ${catalog.nombre}`}>
                          <DeletionRequestControls
                            catalogId={catalog.catalogo_id}
                            catalogName={catalog.nombre}
                            borradoSolicitado={Boolean(catalog.borrado_solicitado)}
                            solicitadoPor={catalog.borrado_solicitado_por ?? null}
                            asMenuItem
                          />
                        </RowActionButtons>
                      </div>
                    </td>
                    </Can>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          </>
        )}
      </Card>
    </PageContainer>
  );
}
