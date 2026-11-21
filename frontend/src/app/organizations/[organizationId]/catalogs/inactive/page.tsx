import { Archive } from "lucide-react";

import Can from "@/components/Can";
import DeletionRequestControls from "@/components/DeletionRequestControls";
import ReactivateCatalogButton from "@/components/ReactivateCatalogButton";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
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
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead className={theadClass}>
                <tr>
                  <th className={thClass}>Catálogo</th>
                  {/* Tabla física, solicitud de borrado y acciones son administración del catálogo: solo ADMIN y SUPER_ADMIN. */}
                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <th className={thClass}>Tabla</th>
                  </Can>
                  <th className={thClass}>Última actualización</th>
                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <th className={thClass}>Solicitud de eliminación</th>
                    <th className={thClass}>Acciones</th>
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
                      {catalog.fecha_actualizacion
                        ? catalog.fecha_actualizacion.slice(0, 10)
                        : "—"}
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
                      <div className="flex flex-wrap items-start gap-3">
                        <ReactivateCatalogButton
                          catalogId={catalog.catalogo_id}
                        />

                        {/* Reactivar es la acción normal; la solicitud de borrado (destructiva) va separada. */}
                        <span className="mt-1 hidden h-6 w-px bg-line sm:block" aria-hidden="true" />

                        <DeletionRequestControls
                          catalogId={catalog.catalogo_id}
                          catalogName={catalog.nombre}
                          borradoSolicitado={Boolean(catalog.borrado_solicitado)}
                          solicitadoPor={catalog.borrado_solicitado_por ?? null}
                        />
                      </div>
                    </td>
                    </Can>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </PageContainer>
  );
}
