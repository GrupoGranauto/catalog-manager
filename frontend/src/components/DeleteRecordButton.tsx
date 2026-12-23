"use client";

import { Trash2 } from "lucide-react";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { usePublishRowActionFeedback } from "@/lib/rowActionFeedback";
import { recordLockKey, runWithRowLock, useRowLocked } from "@/lib/rowActionLock";
import { parseTemporalFailure } from "@/lib/temporalErrors";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";
import { btnIconDanger } from "@/components/ui/buttons";
import { RowMenuItem } from "@/components/ui/RowActionsMenu";
import RowMenuFeedback from "@/components/ui/RowMenuFeedback";

interface DeleteRecordButtonProps {
  catalogId: string;
  registroId: string;
  // Dentro de un RowActionsMenu: el disparador es un ítem del menú (misma confirmación, mismos textos, misma llamada).
  asMenuItem?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Eliminar un registro. El dialogo se queda abierto con el loader «Eliminando registro...» mientras dura la solicitud real y la recarga de la lista; si falla, el motivo real queda visible en
// el dialogo y se puede reintentar o cancelar. No hay exito antes de la respuesta 2xx ni segunda confirmacion mientras dura.
export default function DeleteRecordButton({
  catalogId,
  registroId,
  asMenuItem = false,
}: DeleteRecordButtonProps) {
  const { run, busy } = useGuardedAction();
  const { refresh, refreshing } = useRefreshPending();
  const working = busy || refreshing;

  const [error, setError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [completed, setCompleted] = useState(false);
  const finished = completed && !working;
  const dialogOpen = confirmOpen && !finished;
  const locked = useRowLocked(recordLockKey(catalogId, registroId));
  // En un menú, el error posterior al diálogo se dibuja FUERA del panel oculto (RowMenuFeedback); el diálogo ya muestra el progreso.
  usePublishRowActionFeedback(`delete-record:${catalogId}:${registroId}`, asMenuItem, null, error && !dialogOpen ? error : null);

  // Turno SÍNCRONO por entidad antes de la petición: la tarjeta móvil y la tabla no pueden enviarla a la vez (ver lib/rowActionLock).
  async function handleDelete() {
    await runWithRowLock(recordLockKey(catalogId, registroId), null, sendDeletion);
  }

  async function sendDeletion() {
    setCompleted(false);
    setError(null);

    const outcome = await run(async () => {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/records/${registroId}`, { method: "DELETE" });

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        // El motivo puede venir como texto o como {code, message} (p. ej. auditoria no asegurada): nunca se muestra el objeto.
        throw new Error(parseTemporalFailure(response.status, errorData, "No se pudo eliminar el registro").message);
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
    <div role={asMenuItem ? "none" : undefined}>
      {asMenuItem ? (
        <RowMenuItem
          icon={Trash2}
          danger
          disabled={working || locked}
          onSelect={() => {
            setCompleted(false);
            setError(null);
            setConfirmOpen(true);
          }}
        >
          Eliminar
        </RowMenuItem>
      ) : (
        <button
          type="button"
          onClick={() => {
            setCompleted(false);
            setError(null);
            setConfirmOpen(true);
          }}
          disabled={working}
          aria-busy={working || undefined}
          data-tooltip={working ? "Eliminando registro..." : "Eliminar registro"}
          aria-label="Eliminar registro"
          className={btnIconDanger}
        >
          <Trash2
            className={`h-4 w-4 ${working ? "animate-pulse" : ""}`}
            aria-hidden="true"
          />
        </button>
      )}

      {asMenuItem && <RowMenuFeedback feedbackKey={`delete-record:${catalogId}:${registroId}`} />}

      {error && !dialogOpen && !asMenuItem && (
        <p role="alert" className="mt-1 max-w-[12rem] whitespace-normal text-xs text-danger">
          {error}
        </p>
      )}

      <ConfirmDialog
        open={dialogOpen}
        title="Eliminar registro"
        description="¿Seguro que deseas eliminar este registro?"
        confirmLabel="Eliminar"
        confirmIcon={<Trash2 className="h-4 w-4" aria-hidden="true" />}
        loading={working}
        loadingLabel="Eliminando registro..."
        onConfirm={handleDelete}
        onCancel={() => setConfirmOpen(false)}
      >
        {error && (
          <Alert tone="danger">
            {error}
          </Alert>
        )}
      </ConfirmDialog>
    </div>
  );
}
