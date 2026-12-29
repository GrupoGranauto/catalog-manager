import { Trash2 } from "lucide-react";
import Link from "next/link";

import DeletionRequestControls from "@/components/DeletionRequestControls";
import DeletionStatusBadge from "@/components/access/DeletionStatusBadge";
import UserDeletionActions from "@/components/access/UserDeletionActions";
import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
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
import type { DeletionRequestsResponse, UserDeletionRequest } from "@/services/deletionRequests";

// Solicitudes de borrado definitivo: la misma vista en la página /deletion-requests y en Configuración. Sin datos propios: cada una los lee a su manera.
export const DELETION_REQUESTS_DESCRIPTION =
  "Borrados definitivos que esperan la aprobación de un SUPER_ADMIN: catálogos inactivos (de uno distinto de quien lo solicitó) y usuarios desactivados.";

export function deletionPendingLabel(total: number, usersFailed: boolean): string {
  return `${total === 1 ? "1 pendiente" : `${total} pendientes`}${usersFailed ? " (sin usuarios)" : ""}`;
}

export function DeletionRequestsHelp() {
  return (
    <ul className="space-y-1 text-sm text-muted">
      <li>
        <strong className="font-semibold text-danger">Aprobar</strong> elimina el catálogo (y, si lo eliges, su tabla física en BigQuery) o al usuario. No se puede deshacer.
      </li>

      <li>
        <strong className="font-semibold text-ink">Rechazar</strong> cancela la solicitud: el catálogo se queda en Catálogos inactivos y el usuario sigue desactivado.
      </li>
    </ul>
  );
}

export default function DeletionRequestsList({
  response,
  users,
  usersFailed,
}: {
  response: DeletionRequestsResponse;
  users: UserDeletionRequest[];
  usersFailed: boolean;
}) {
  return (
    <>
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
                    Solicitada por {user.solicitado_por || "—"} · {instantDay(user.solicitado_en) ?? "—"} · usuario desactivado
                  </p>
                  <DeletionStatusBadge kind="user" id={user.usuario_id} />
                </div>

                <RowActionButtons label={`Acciones de ${user.nombre || user.email}`}>
                  <UserDeletionActions userId={user.usuario_id} email={user.email} />
                </RowActionButtons>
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

                  <RowActionButtons label={`Acciones de ${request.nombre}`}>
                    <DeletionRequestControls
                      catalogId={request.catalogo_id}
                      catalogName={request.nombre}
                      borradoSolicitado
                      solicitadoPor={request.borrado_solicitado_por}
                      asMenuItem
                      progressInBadge
                    />
                  </RowActionButtons>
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
                  {instantDay(request.fecha_actualizacion) ?? "—"}
                </p>

                <DeletionStatusBadge kind="catalog" id={request.catalogo_id} idle="Pendiente" />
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
                      {instantDay(request.fecha_actualizacion) ?? "—"}
                    </td>

                    <td className={tdClass}>
                      <DeletionStatusBadge kind="catalog" id={request.catalogo_id} idle="Pendiente" />
                    </td>

                    <td className={tdWrapClass}>
                      {/* Rechazar y Aprobar (destructiva, al final) van en el menú ⋮ de la fila. */}
                      <div className="flex justify-end">
                        <RowActionButtons label={`Acciones de ${request.nombre}`}>
                          <DeletionRequestControls
                            catalogId={request.catalogo_id}
                            catalogName={request.nombre}
                            borradoSolicitado
                            solicitadoPor={request.borrado_solicitado_por}
                            asMenuItem
                            progressInBadge
                          />
                        </RowActionButtons>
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
    </>
  );
}
