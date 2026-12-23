"use client";

import { Archive, RotateCcw } from "lucide-react";
import { useState } from "react";

import Alert from "@/components/ui/Alert";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { RowMenuItem } from "@/components/ui/RowActionsMenu";
import RowMenuFeedback from "@/components/ui/RowMenuFeedback";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { recordLockKey, runWithRowLock, useRowLocked } from "@/lib/rowActionLock";
import { usePublishRowActionFeedback } from "@/lib/rowActionFeedback";
import { parseTemporalFailure } from "@/lib/temporalErrors";
import { useGuardedAction } from "@/lib/useGuardedAction";
import { useVisibleDataStale, whenVisibleDataSettled } from "@/lib/visibleData";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

const MODES = {
  deactivate: {
    icon: Archive, danger: true, label: "Dar de baja", title: "Dar de baja registro",
    description: "El registro se conserva y deja de aparecer entre los activos. Un administrador puede reactivarlo.",
    loading: "Dando de baja...", failure: "No se pudo dar de baja el registro", method: "DELETE", path: "",
  },
  reactivate: {
    icon: RotateCcw, danger: false, label: "Reactivar", title: "Reactivar registro",
    description: "El registro vuelve a aparecer entre los activos.",
    loading: "Reactivando...", failure: "No se pudo reactivar el registro", method: "POST", path: "/reactivate",
  },
} as const;

// Baja y reactivacion de un registro (catalogo que conserva bajas), como item del menu de la fila. Mismas garantias que «Eliminar»: turno por fila, dialogo abierto con loader hasta la
// respuesta y sin exito antes del 2xx.
export default function RecordStatusButton({ catalogId, registroId, mode, refreshAndWait }: { catalogId: string; registroId: string; mode: keyof typeof MODES; refreshAndWait: () => Promise<void> }) {
  const action = MODES[mode];
  const { run, busy } = useGuardedAction();
  const [refreshing, setRefreshing] = useState(false);
  const working = busy || refreshing;

  const [error, setError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [completed, setCompleted] = useState(false);
  const finished = completed && !working;
  const dialogOpen = confirmOpen && !finished;
  const rowLocked = useRowLocked(recordLockKey(catalogId, registroId));
  const stale = useVisibleDataStale(catalogId);
  const locked = rowLocked || stale;
  const feedbackKey = `${mode}-record:${catalogId}:${registroId}`;
  usePublishRowActionFeedback(feedbackKey, true, null, error && !dialogOpen ? error : null);

  async function handleConfirm() {
    await runWithRowLock(recordLockKey(catalogId, registroId), null, send);
  }

  async function send() {
    setCompleted(false);
    setError(null);

    const outcome = await run(async () => {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/records/${registroId}${action.path}`, { method: action.method });

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        throw new Error(parseTemporalFailure(response.status, errorData, action.failure).message);
      }
    });

    if (outcome.status === "failed") {
      setError(errorMessage(outcome.error));
    } else if (outcome.status === "done") {
      // El turno de la fila y el dialogo siguen ocupados hasta que las filas visibles son las nuevas.
      setRefreshing(true);

      try {
        await refreshAndWait();
        await whenVisibleDataSettled(catalogId);
      } finally {
        setRefreshing(false);
        setCompleted(true);
      }
    }
  }

  return (
    <div role="none">
      <RowMenuItem
        icon={action.icon}
        danger={action.danger}
        disabled={working || locked}
        onSelect={() => {
          setCompleted(false);
          setError(null);
          setConfirmOpen(true);
        }}
      >
        {action.label}
      </RowMenuItem>

      <RowMenuFeedback feedbackKey={feedbackKey} />

      <ConfirmDialog
        open={dialogOpen}
        title={action.title}
        description={action.description}
        confirmLabel={action.label}
        tone={action.danger ? "danger" : "primary"}
        loading={working}
        loadingLabel={action.loading}
        onConfirm={handleConfirm}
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
