"use client";

import { ClipboardList, SearchX } from "lucide-react";
import { useMemo, useState, useSyncExternalStore } from "react";

import Badge, { type BadgeTone } from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import FilterBar from "@/components/ui/FilterBar";
import { inputClass } from "@/components/ui/FormField";
import {
  tableClass,
  tbodyClass,
  tdClass,
  tdMutedClass,
  theadClass,
  thClass,
  trClass,
} from "@/components/ui/table";
import { formatInstantLocale, instantDay } from "@/lib/hermosillo";
import type { AuditEvent } from "@/services/audit";

function actionTone(action: string): BadgeTone {
  if (action.startsWith("REACTIVATE")) return "success";

  if (
    action.startsWith("DELETE") ||
    action.startsWith("DEACTIVATE") ||
    action.startsWith("REVOKE") ||
    action.startsWith("REJECT")
  ) {
    return "danger";
  }

  if (action.startsWith("CREATE_OR_UPDATE") || action.startsWith("UPDATE")) {
    return "primary";
  }

  if (
    action.startsWith("CREATE") ||
    action.startsWith("ASSIGN") ||
    action.startsWith("IMPORT") ||
    action.startsWith("UPLOAD")
  ) {
    return "success";
  }

  if (action.startsWith("REQUEST") || action.startsWith("APPROVE")) {
    return "warning";
  }

  if (action.startsWith("EXPORT")) return "accent";

  return "neutral";
}

// Etiquetas legibles; el valor original del backend se conserva (filtro y
// tooltip). Una acción no contemplada se muestra con su código original.
const ACTION_LABELS: Record<string, string> = {
  CREATE_RECORD: "Crear registro",
  UPDATE_RECORD: "Actualizar registro",
  DELETE_RECORD: "Eliminar registro",
  IMPORT_RECORDS: "Importar registros",
  EXPORT_RECORDS: "Exportar registros",
  UPLOAD_IMAGE: "Subir imagen",
  SAVE_CATALOG_FILTER: "Fijar filtro predeterminado",
  DELETE_CATALOG_FILTER: "Quitar filtro predeterminado",
  CREATE_CATALOG: "Crear catálogo",
  IMPORT_CATALOG_FROM_FILE: "Importar catálogo desde archivo",
  DEACTIVATE_CATALOG: "Desactivar catálogo",
  REACTIVATE_CATALOG: "Reactivar catálogo",
  REQUEST_DELETE_CATALOG: "Solicitar eliminación de catálogo",
  APPROVE_DELETE_CATALOG: "Aprobar eliminación de catálogo",
  REJECT_DELETE_CATALOG: "Rechazar eliminación de catálogo",
  CREATE_FIELD: "Crear campo",
  UPDATE_FIELD: "Actualizar campo",
  DELETE_FIELD: "Eliminar campo",
  CREATE_OR_UPDATE_TABLE: "Crear/actualizar tabla",
  CANCEL_CATALOG_CREATION: "Cancelar creación de catálogo",
  CANCEL_PENDING_FIELDS: "Descartar campos pendientes",
  CREATE_ORGANIZATION: "Crear organización",
  UPDATE_ORGANIZATION: "Actualizar organización",
  ASSIGN_ROLE: "Asignar rol",
  REVOKE_ROLE: "Revocar rol",
  USER_CREATED: "Agregar usuario",
  USER_DEACTIVATED: "Desactivar usuario",
  USER_REACTIVATED: "Reactivar usuario",
  USER_DELETION_REQUESTED: "Solicitar eliminación de usuario",
  USER_DELETION_REJECTED: "Rechazar eliminación de usuario",
  USER_DELETED: "Eliminar usuario",
  USER_DELETION_FAILED: "Eliminación de usuario fallida",
  ORG_ROLE_GRANTED: "Conceder acceso a organización",
  ORG_ROLE_CHANGED: "Cambiar rol",
  ORG_ROLE_REVOKED: "Revocar acceso a organización",
  CATALOG_ACCESS_GRANTED: "Conceder catálogo",
  CATALOG_ACCESS_REVOKED: "Revocar catálogo",
};

function actionLabel(action: string): string {
  return ACTION_LABELS[action] || action;
}

// Día calendario de Hermosillo (el mismo que ve el usuario en la columna Fecha).
function localDay(value: string): string | null {
  return instantDay(value);
}

const subscribeNothing = () => () => {};

function ValueCell({ before, after }: { before: string | null; after: string | null }) {
  if (!before && !after) {
    return <span className="text-muted">-</span>;
  }

  const full = `${before || "-"} → ${after || "-"}`;

  return (
    <span
      className="flex max-w-md items-center gap-1.5"
      data-tooltip={full}
    >
      <span className="min-w-0 max-w-[12rem] truncate text-muted">
        {before === null || before === "" ? "-" : before}
      </span>

      <span className="shrink-0 text-primary">→</span>

      <span className="min-w-0 max-w-[12rem] truncate">
        {after === null || after === "" ? "-" : after}
      </span>
    </span>
  );
}

export default function AuditLog({ events }: { events: AuditEvent[] }) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [action, setAction] = useState("");

  // Las fechas se formatean en el navegador (zona horaria del usuario); en el
  // render del servidor se deja vacío para no provocar diferencias de hidratación.
  const mounted = useSyncExternalStore(
    subscribeNothing,
    () => true,
    () => false
  );

  const actions = useMemo(
    () =>
      Array.from(new Set(events.map((event) => event.accion))).sort((a, b) =>
        actionLabel(a).localeCompare(actionLabel(b), "es")
      ),
    [events]
  );

  const filtered = useMemo(
    () =>
      events.filter((event) => {
        if (action && event.accion !== action) {
          return false;
        }

        if (from || to) {
          const day = localDay(event.fecha_evento);

          if (day === null) {
            return false;
          }

          if (from && day < from) return false;
          if (to && day > to) return false;
        }

        return true;
      }),
    [events, from, to, action]
  );

  const hasFilters = Boolean(from || to || action);

  function clearFilters() {
    setFrom("");
    setTo("");
    setAction("");
  }

  if (events.length === 0) {
    return (
      <Card padded={false}>
        <EmptyState
          icon={ClipboardList}
          title="No hay eventos de auditoría todavía."
        />
      </Card>
    );
  }

  return (
    <div className="space-y-4">

      <Card padded={false} className="overflow-hidden">
        <div className="border-b border-line p-4">
          <FilterBar
            ariaLabel="Filtros de la auditoría"
            filters={
              <>
                <label className="block text-sm font-medium text-ink">
                  Desde
                  <input
                    type="date"
                    value={from}
                    max={to || undefined}
                    onChange={(event) => setFrom(event.target.value)}
                    className={`${inputClass} mt-1.5 w-44`}
                  />
                </label>

                <label className="block text-sm font-medium text-ink">
                  Hasta
                  <input
                    type="date"
                    value={to}
                    min={from || undefined}
                    onChange={(event) => setTo(event.target.value)}
                    className={`${inputClass} mt-1.5 w-44`}
                  />
                </label>

                <label className="block text-sm font-medium text-ink">
                  Tipo de evento
                  <select
                    value={action}
                    onChange={(event) => setAction(event.target.value)}
                    className={`${inputClass} mt-1.5 w-64`}
                  >
                    <option value="">Todos los eventos</option>

                    {actions.map((item) => (
                      <option key={item} value={item}>
                        {actionLabel(item)}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            }
            summary={hasFilters ? `${filtered.length} de ${events.length} eventos` : undefined}
            chips={[
              ...(from ? [{ id: "from", label: `Desde: ${from}`, onRemove: () => setFrom("") }] : []),
              ...(to ? [{ id: "to", label: `Hasta: ${to}`, onRemove: () => setTo("") }] : []),
              ...(action ? [{ id: "action", label: `Tipo: ${actionLabel(action)}`, onRemove: () => setAction("") }] : []),
            ]}
            onClearAll={clearFilters}
          />
        </div>

        {filtered.length === 0 ? (
          <EmptyState
            icon={SearchX}
            title="Sin resultados"
            description="Ningún evento cumple los filtros elegidos."
            action={
              <button
                type="button"
                onClick={clearFilters}
                className="text-sm font-medium text-primary underline-offset-2 hover:underline"
              >
                Limpiar filtros
              </button>
            }
          />
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass} aria-label="Eventos de auditoría">
              <thead className={theadClass}>
                <tr>
                  <th scope="col" className={thClass}>Fecha</th>
                  <th scope="col" className={thClass}>Usuario</th>
                  <th scope="col" className={thClass}>Acción</th>
                  <th scope="col" className={thClass}>Catálogo</th>
                  <th scope="col" className={thClass}>Campo</th>
                  <th scope="col" className={thClass}>Antes → Después</th>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {filtered.map((event) => (
                  <tr key={event.auditoria_id} className={trClass}>
                    <td className={tdMutedClass}>
                      {mounted
                        ? formatInstantLocale(event.fecha_evento, undefined, undefined, "—")
                        : ""}
                    </td>

                    <td className={tdClass}>
                      {event.usuario_email || event.usuario_id}
                    </td>

                    <td className={tdClass}>
                      <span tabIndex={0} data-tooltip={event.accion} className="inline-flex rounded-full">
                        <Badge tone={actionTone(event.accion)}>
                          {actionLabel(event.accion)}
                          <span className="sr-only"> ({event.accion})</span>
                        </Badge>
                      </span>
                    </td>

                    <td className={tdClass}>{event.catalogo_nombre || "-"}</td>

                    <td className={tdClass}>{event.campo || "-"}</td>

                    <td className={tdClass}>
                      <ValueCell
                        before={event.valor_anterior}
                        after={event.valor_nuevo}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
