import { Archive } from "lucide-react";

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
        description="Catálogos desactivados. Sus tablas físicas y datos en BigQuery siguen intactos."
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
                  <th className={thClass}>Tabla</th>
                  <th className={thClass}>Última actualización</th>
                  <th className={thClass}>Solicitud de eliminación</th>
                  <th className={thClass}>Acciones</th>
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

                    <td className={tdMutedClass}>{catalog.tabla_bigquery}</td>

                    <td className={tdMutedClass}>
                      {catalog.fecha_actualizacion
                        ? catalog.fecha_actualizacion.slice(0, 10)
                        : "—"}
                    </td>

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
                      <div className="flex flex-wrap items-start gap-2">
                        <ReactivateCatalogButton
                          catalogId={catalog.catalogo_id}
                        />

                        <DeletionRequestControls
                          catalogId={catalog.catalogo_id}
                          catalogName={catalog.nombre}
                          borradoSolicitado={Boolean(catalog.borrado_solicitado)}
                          solicitadoPor={catalog.borrado_solicitado_por ?? null}
                        />
                      </div>
                    </td>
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
