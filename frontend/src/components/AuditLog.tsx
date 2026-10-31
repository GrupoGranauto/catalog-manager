"use client";

import { ClipboardList, SearchX } from "lucide-react";
import { useMemo, useState, useSyncExternalStore } from "react";

import Badge, { type BadgeTone } from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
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
  ORG_ROLE_GRANTED: "Conceder acceso a organización",
  ORG_ROLE_CHANGED: "Cambiar rol",
  ORG_ROLE_REVOKED: "Revocar acceso a organización",
  CATALOG_ACCESS_GRANTED: "Conceder catálogo",
  CATALOG_ACCESS_REVOKED: "Revocar catálogo",
};

function actionLabel(action: string): string {
  return ACTION_LABELS[action] || action;
}

// Día calendario local (el mismo que ve el usuario en la columna Fecha).
function localDay(value: string): string | null {
  const date = new Date(value);

  if (Number.isNaN(date.getTime())) {
    return null;
  }

  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");

  return `${date.getFullYear()}-${month}-${day}`;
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
      title={full}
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
      <Card>
        <div className="flex flex-wrap items-end gap-4">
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

          {hasFilters && (
            <button
              type="button"
              onClick={() => {
                setFrom("");
                setTo("");
                setAction("");
              }}
              className="pb-2 text-sm font-medium text-primary underline-offset-2 hover:underline"
            >
              Limpiar filtros
            </button>
          )}
        </div>

        {hasFilters && (
          <p className="mt-3 text-xs text-muted">
            {filtered.length} de {events.length} eventos
          </p>
        )}
      </Card>

      <Card padded={false} className="overflow-hidden">
        {filtered.length === 0 ? (
          <EmptyState
            icon={SearchX}
            title="Sin resultados"
            description="Ningún evento cumple los filtros elegidos."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead className={theadClass}>
                <tr>
                  <th className={thClass}>Fecha</th>
                  <th className={thClass}>Usuario</th>
                  <th className={thClass}>Acción</th>
                  <th className={thClass}>Catálogo</th>
                  <th className={thClass}>Campo</th>
                  <th className={thClass}>Antes → Después</th>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {filtered.map((event) => (
                  <tr key={event.auditoria_id} className={trClass}>
                    <td className={tdMutedClass}>
                      {mounted
                        ? new Date(event.fecha_evento).toLocaleString()
                        : ""}
                    </td>

                    <td className={tdClass}>
                      {event.usuario_email || event.usuario_id}
                    </td>

                    <td className={tdClass}>
                      <span title={event.accion}>
                        <Badge tone={actionTone(event.accion)}>
                          {actionLabel(event.accion)}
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
