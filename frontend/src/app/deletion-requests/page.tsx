import { ShieldAlert, Trash2 } from "lucide-react";
import Link from "next/link";

import DeletionRequestControls from "@/components/DeletionRequestControls";
import UserDeletionActions from "@/components/access/UserDeletionActions";
import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import RowActionsMenu from "@/components/ui/RowActionsMenu";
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
  getUserDeletionRequests,
  type DeletionRequestsResponse,
  type UserDeletionRequest,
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
    // M9-N4: el 403 ya redirige en services/api; un fallo del servidor o de red no se presenta como falta de permiso.
    if (!(error instanceof Error && error.message.startsWith("Error API: 404"))) {
      throw error;
    }
    forbidden = true;
  }

  // Aparte: si fallara, las solicitudes de catalogos se siguen mostrando.
  let users: UserDeletionRequest[] = [];
  // Si esa lectura falla no se presenta como «no hay solicitudes».
  let usersFailed = false;

  if (!forbidden) {
    try {
      users = (await getUserDeletionRequests()).data;
    } catch (error) {
      if (isRedirectError(error)) {
        throw error;
      }

      usersFailed = true;
    }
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
          <Badge tone={response.total + users.length > 0 ? "warning" : "neutral"}>
            {response.total + users.length === 1 ? "1 pendiente" : `${response.total + users.length} pendientes`}
            {usersFailed ? " (sin usuarios)" : ""}
          </Badge>
        }
        description="Borrados definitivos que esperan la aprobación de un SUPER_ADMIN: catálogos inactivos (de uno distinto de quien lo solicitó) y usuarios desactivados."
        meta={
          <ul className="space-y-1 text-sm text-muted">
            <li>
              <strong className="font-semibold text-danger">Aprobar</strong> elimina el catálogo (y, si lo eliges, su tabla física en BigQuery) o al usuario. No se puede deshacer.
            </li>

            <li>
              <strong className="font-semibold text-ink">Rechazar</strong> cancela la solicitud: el catálogo se queda en Catálogos inactivos y el usuario sigue desactivado.
            </li>
          </ul>
        }
      />

      {usersFailed && <Alert tone="warning">No pudimos cargar las solicitudes de usuarios por ahora. Recarga la página para intentarlo de nuevo.</Alert>}

      {users.length > 0 && (
        <Card padded={false} className="overflow-hidden">
          <h2 className="border-b border-line px-4 py-3 text-sm font-semibold text-ink">Usuarios</h2>

          <ul className="divide-y divide-line">
            {users.map((user) => (
              <li key={user.usuario_id} className="flex items-start justify-between gap-3 p-4">
                <div className="min-w-0">
                  <p className="font-medium text-ink">{user.nombre || user.email}</p>
                  <p className="text-xs text-muted">{user.email}</p>
                  <p className="mt-1 text-xs text-muted">
                    Solicitada por {user.solicitado_por || "—"} · {user.solicitado_en ? String(user.solicitado_en).slice(0, 10) : "—"} · usuario desactivado
                  </p>
                </div>

                <RowActionsMenu label={`Acciones de ${user.nombre || user.email}`}>
                  <UserDeletionActions userId={user.usuario_id} email={user.email} />
                </RowActionsMenu>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {(response.total > 0 || users.length === 0) && (
      <Card padded={false} className="overflow-hidden">
        {response.total === 0 ? (
          <EmptyState
            icon={Trash2}
            title={usersFailed ? "No hay solicitudes de catálogos pendientes." : "No hay solicitudes pendientes."}
            description="Cuando un administrador solicite borrar definitivamente un catálogo inactivo, aparecerá aquí."
          />
        ) : (
          <>
          {/* Móvil (< 768 px): una tarjeta priorizada por solicitud (catálogo, organización, quién y cuándo, estado y acciones), sin siete columnas horizontales. */}
          <ul className="divide-y divide-line md:hidden">
            {response.data.map((request) => (
              <li key={request.catalogo_id} className="space-y-2 p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="font-medium text-ink">{request.nombre}</p>

                    <p className="mt-0.5 text-xs text-muted">{request.descripcion || "Sin descripción"}</p>
                  </div>

                  <RowActionsMenu label={`Acciones de ${request.nombre}`}>
                    <DeletionRequestControls
                      catalogId={request.catalogo_id}
                      catalogName={request.nombre}
                      borradoSolicitado
                      solicitadoPor={request.borrado_solicitado_por}
                      asMenuItem
                    />
                  </RowActionsMenu>
                </div>

                <p className="text-sm">
                  <Link
                    href={`/organizations/${request.organizacion_id}/catalogs/inactive`}
                    className="font-medium text-primary underline-offset-2 hover:underline"
                  >
                    {request.organizacion_nombre || "Organización"}
                  </Link>

                  {request.organizacion_codigo && (
                    <span className="ml-2">
                      <Badge tone="neutral">{request.organizacion_codigo}</Badge>
                    </span>
                  )}
                </p>

                <p className="text-xs text-muted">
                  Solicitada por {request.borrado_solicitado_por || "—"} ·{" "}
                  {request.fecha_actualizacion ? request.fecha_actualizacion.slice(0, 10) : "—"}
                </p>

                <Badge tone="warning">Pendiente</Badge>
              </li>
            ))}
          </ul>

          <div className="hidden overflow-x-auto md:block">
            <table className={tableClass} aria-label="Solicitudes de borrado definitivo">
              <thead className={theadClass}>
                <tr>
                  <th scope="col" className={thClass}>Catálogo</th>
                  <th scope="col" className={thClass}>Organización</th>
                  <th scope="col" className={thClass}>Tabla</th>
                  <th scope="col" className={thClass}>Solicitada por</th>
                  <th scope="col" className={thClass}>Fecha</th>
                  <th scope="col" className={thClass}>Estado</th>
                  <th scope="col" className={`${thClass} text-right`}>Acciones</th>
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
                      {/* Rechazar y Aprobar (destructiva, al final) van en el menú ⋮ de la fila. */}
                      <div className="flex justify-end">
                        <RowActionsMenu label={`Acciones de ${request.nombre}`}>
                          <DeletionRequestControls
                            catalogId={request.catalogo_id}
                            catalogName={request.nombre}
                            borradoSolicitado
                            solicitadoPor={request.borrado_solicitado_por}
                            asMenuItem
                          />
                        </RowActionsMenu>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          </>
        )}
      </Card>
      )}
    </PageContainer>
  );
}
