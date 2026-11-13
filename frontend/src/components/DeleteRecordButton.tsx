"use client";

import { Trash2 } from "lucide-react";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";

interface DeleteRecordButtonProps {
  catalogId: string;
  registroId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Eliminar un registro. El dialogo se queda abierto con el loader «Eliminando registro...» mientras dura la solicitud real y la recarga de la lista; si falla, el motivo real queda visible en
// el dialogo y se puede reintentar o cancelar. No hay exito antes de la respuesta 2xx ni segunda confirmacion mientras dura.
export default function DeleteRecordButton({
  catalogId,
  registroId,
}: DeleteRecordButtonProps) {
  const { run, busy } = useGuardedAction();
  const { refresh, refreshing } = useRefreshPending();
  const working = busy || refreshing;

  const [error, setError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [completed, setCompleted] = useState(false);
  const finished = completed && !working;
  const dialogOpen = confirmOpen && !finished;

  async function handleDelete() {
    setCompleted(false);
    setError(null);

    const outcome = await run(async () => {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/records/${registroId}`, { method: "DELETE" });

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        throw new Error(errorData?.detail || "No se pudo eliminar el registro");
      }
    });

    if (outcome.status === "failed") {
      setError(errorMessage(outcome.error));
    } else if (outcome.status === "done") {
      setCompleted(true);
      refresh();
    }
  }

  return (
    <div>
      <button
        type="button"
        onClick={() => {
          setCompleted(false);
          setError(null);
          setConfirmOpen(true);
        }}
        disabled={working}
        aria-busy={working || undefined}
        title={working ? "Eliminando registro..." : "Eliminar registro"}
        aria-label="Eliminar registro"
        className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-line text-danger transition hover:border-danger/40 hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50"
      >
        <Trash2
          className={`h-4 w-4 ${working ? "animate-pulse" : ""}`}
          aria-hidden="true"
        />
      </button>

      {error && !dialogOpen && (
        <p role="alert" className="mt-1 max-w-[12rem] whitespace-normal text-xs text-danger">
          {error}
        </p>
      )}

      <ConfirmDialog
        open={dialogOpen}
        title="Eliminar registro"
        description="¿Seguro que deseas eliminar este registro?"
        confirmLabel="Eliminar"
        loading={working}
        loadingLabel="Eliminando registro..."
        onConfirm={handleDelete}
        onCancel={() => setConfirmOpen(false)}
      >
        {error && (
          <p role="alert" className="rounded-lg border border-danger/30 bg-danger-soft p-3 text-sm text-danger">
            {error}
          </p>
        )}
      </ConfirmDialog>
    </div>
  );
}
