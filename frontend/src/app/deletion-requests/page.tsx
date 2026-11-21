import { ShieldAlert, Trash2 } from "lucide-react";
import Link from "next/link";

import DeletionRequestControls from "@/components/DeletionRequestControls";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { btnSecondary } from "@/components/ui/buttons";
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
import { isRedirectError } from "@/services/api";
import {
  getDeletionRequests,
  type DeletionRequestsResponse,
} from "@/services/deletionRequests";

export default async function DeletionRequestsPage() {
  let response: DeletionRequestsResponse | null = null;
  let forbidden = false;

  try {
    response = await getDeletionRequests();
  } catch (error) {
    if (isRedirectError(error)) {
      throw error;
    }
    forbidden = true;
  }

  if (forbidden || !response) {
    return (
      <PageContainer narrow>
        <Card padded={false}>
          <EmptyState
            icon={ShieldAlert}
            title="No tienes permiso para ver esto."
            description="Esta vista es solo para SUPER_ADMIN."
            action={
              <Link href="/" className={btnSecondary}>
                Volver al inicio
              </Link>
            }
          />
        </Card>
      </PageContainer>
    );
  }

  return (
    <PageContainer>
      <PageHeader
        title="Solicitudes de borrado definitivo"
        status={
          <Badge tone={response.total > 0 ? "warning" : "neutral"}>
            {response.total === 1 ? "1 pendiente" : `${response.total} pendientes`}
          </Badge>
        }
        description="Catálogos inactivos cuyo borrado definitivo espera la aprobación de un SUPER_ADMIN distinto de quien lo solicitó, de todas las organizaciones."
        meta={
          <ul className="space-y-1 text-sm text-muted">
            <li>
              <strong className="font-semibold text-danger">Aprobar</strong> elimina el catálogo y, si lo eliges, también su tabla física en BigQuery. No se puede deshacer.
            </li>

            <li>
              <strong className="font-semibold text-ink">Rechazar</strong> cancela la solicitud: el catálogo se queda en Catálogos inactivos.
            </li>
          </ul>
        }
      />

      <Card padded={false} className="overflow-hidden">
        {response.total === 0 ? (
          <EmptyState
            icon={Trash2}
            title="No hay solicitudes pendientes."
            description="Cuando un administrador solicite borrar definitivamente un catálogo inactivo, aparecerá aquí."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead className={theadClass}>
                <tr>
                  <th className={thClass}>Catálogo</th>
                  <th className={thClass}>Organización</th>
                  <th className={thClass}>Tabla</th>
                  <th className={thClass}>Solicitada por</th>
                  <th className={thClass}>Fecha</th>
                  <th className={thClass}>Estado</th>
                  <th className={thClass}>Acciones</th>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {response.data.map((request) => (
                  <tr
                    key={request.catalogo_id}
                    className={`${trClass} align-top`}
                  >
                    <td className={tdWrapClass}>
                      <p className="font-medium">{request.nombre}</p>

                      <p className="mt-0.5 max-w-xs whitespace-normal text-xs text-muted">
                        {request.descripcion || "Sin descripción"}
                      </p>
                    </td>

                    <td className={tdWrapClass}>
                      <Link
                        href={`/organizations/${request.organizacion_id}/catalogs/inactive`}
                        className="font-medium text-primary underline-offset-2 hover:underline"
                      >
                        {request.organizacion_nombre || "Organización"}
                      </Link>

                      {request.organizacion_codigo && (
                        <span className="ml-2">
                          <Badge tone="neutral">
                            {request.organizacion_codigo}
                          </Badge>
                        </span>
                      )}
                    </td>

                    <td className={tdMutedClass}>{request.tabla_bigquery}</td>

                    <td className={tdMutedClass}>
                      {request.borrado_solicitado_por || "—"}
                    </td>

                    <td className={tdMutedClass}>
                      {request.fecha_actualizacion
                        ? request.fecha_actualizacion.slice(0, 10)
                        : "—"}
                    </td>

                    <td className={tdClass}>
                      <Badge tone="warning">Pendiente</Badge>
                    </td>

                    <td className={tdWrapClass}>
                      <DeletionRequestControls
                        catalogId={request.catalogo_id}
                        catalogName={request.nombre}
                        borradoSolicitado
                        solicitadoPor={request.borrado_solicitado_por}
                      />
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
