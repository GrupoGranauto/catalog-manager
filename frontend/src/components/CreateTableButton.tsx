"use client";

import { Database, RefreshCw } from "lucide-react";
import { useState } from "react";

import LoadingButton from "@/components/ui/LoadingButton";
import { authFetch } from "@/lib/authFetch";
import { MSG_REQUEST_FAILED, parseStructureFailure, requiredTypeName } from "@/lib/structureErrors";
import { TABLE_CHANGED_EVENT } from "@/lib/tableSync";
import { useRefreshPending, useSubmitGuard } from "@/lib/useGuardedAction";

const MSG_TABLE_FAILED = "No se pudo crear/actualizar la tabla física";

interface CreateTableButtonProps {
  catalogId: string;
  tableExists?: boolean;
  variant?: "primary" | "secondary";
  // Motivo por el que aun no se puede CREAR la tabla (p. ej. un historico sin clave de negocio): el boton queda deshabilitado y el motivo se explica junto a el.
  blockedReason?: string | null;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function CreateTableButton({
  catalogId,
  tableExists = false,
  variant = "primary",
  blockedReason = null,
}: CreateTableButtonProps) {
  const { refresh, refreshing } = useRefreshPending();

  const [creating, setCreating] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  // Catalogo de objetivos incompleto (OBJECTIVE_REQUIREMENTS_UNMET): es una condicion de configuracion, no un error del sistema; lleva los tipos que faltan (`missing_types` del backend).
  const [unmet, setUnmet] = useState<{ message: string; missing: string[] } | null>(null);

  async function handleCreate() {
    if (!submitGuard.tryStart()) {
      return;
    }

    setCreating(true);
    setError(null);
    setMessage(null);
    setUnmet(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/create-table`,
        {
          method: "POST",
        }
      );

      const data = await response.json();

      if (!response.ok) {
        const failure = parseStructureFailure(response.status, data);

        if (failure.kind === "objective-unmet") {
          setUnmet({ message: failure.message, missing: failure.missingTypes });

          return;
        }

        throw new Error(failure.message === MSG_REQUEST_FAILED ? MSG_TABLE_FAILED : failure.message);
      }

      const viewLabels: Record<string, string> = { created: "creada", updated: "actualizada", dropped: "eliminada" };
      const viewNote = data.view && viewLabels[data.view.action] ? ` · Vista de campos calculados ${viewLabels[data.view.action]}` : "";

      setMessage(
        (data.added_columns && data.added_columns.length > 0
          ? `${data.message}: ${data.added_columns.join(", ")}`
          : data.message) + viewNote
      );

      refresh();
      window.dispatchEvent(new Event(TABLE_CHANGED_EVENT));       // la pantalla Campos vuelve a leer el estado real de la tabla

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );
    } finally {
      submitGuard.finish();
      setCreating(false);
    }
  }

  const Icon = tableExists ? RefreshCw : Database;

  return (
    <div>
      <LoadingButton
        variant={variant === "primary" ? "primary" : "secondary"}
        onClick={handleCreate}
        loading={creating || refreshing}
        loadingLabel={tableExists ? "Actualizando tabla..." : "Creando tabla..."}
        disabled={blockedReason !== null}
        aria-describedby={blockedReason ? "create-table-blocked" : undefined}
      >
        <Icon className="h-4 w-4" aria-hidden="true" />
        {tableExists ? "Actualizar tabla" : "Crear tabla física"}
      </LoadingButton>

      {blockedReason && (
        <p id="create-table-blocked" role="note" data-create-table-blocked className="mt-2 max-w-md whitespace-normal text-sm text-muted">
          {blockedReason}
        </p>
      )}

      {message && (
        <p className="mt-2 max-w-md whitespace-normal text-sm text-success">
          {message}
        </p>
      )}

      {unmet && (
        <div role="status" data-objective-unmet className="mt-2 max-w-md whitespace-normal rounded-lg border border-warning-border bg-warning-soft p-3 text-sm text-warning">
          <p className="font-medium">{unmet.message}</p>

          {unmet.missing.length > 0 && (
            <>
              <p className="mt-1">Falta:</p>

              <ul className="list-disc pl-5">
                {unmet.missing.map((type) => (
                  <li key={type}>{requiredTypeName(type)}</li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}

      {error && (
        <p className="mt-2 max-w-md whitespace-normal text-sm text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
