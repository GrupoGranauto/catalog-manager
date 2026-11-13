"use client";

import { UserMinus } from "lucide-react";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import LoadingButton from "@/components/ui/LoadingButton";
import { parseApiError } from "@/lib/accessAdmin";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";

interface RevokeRoleButtonProps {
  usuarioOrganizacionId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Revocar un rol. El dialogo se queda abierto con el loader «Revocando rol...» mientras dura la solicitud real y la recarga; si falla, el motivo real queda en el dialogo.
export default function RevokeRoleButton({
  usuarioOrganizacionId,
}: RevokeRoleButtonProps) {
  const { run, busy } = useGuardedAction();
  const { refresh, refreshing } = useRefreshPending();
  const working = busy || refreshing;

  const [error, setError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [completed, setCompleted] = useState(false);
  const finished = completed && !working;
  const dialogOpen = confirmOpen && !finished;

  async function handleRevoke() {
    setCompleted(false);
    setError(null);

    const outcome = await run(async () => {
      const response = await authFetch(`${API_URL}/users/roles/${usuarioOrganizacionId}`, { method: "DELETE" });

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        throw new Error(parseApiError(response.status, errorData, "No se pudo revocar el rol").message);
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
      <LoadingButton
        variant="danger"
        disabled={working}
        onClick={() => {
          setCompleted(false);
          setError(null);
          setConfirmOpen(true);
        }}
      >
        <UserMinus className="h-3.5 w-3.5" aria-hidden="true" />
        Revocar
      </LoadingButton>

      {error && !dialogOpen && (
        <p role="alert" className="mt-1 text-xs text-danger">{error}</p>
      )}

      <ConfirmDialog
        open={dialogOpen}
        title="Revocar rol"
        description="¿Revocar este rol? La persona perderá acceso a esta organización."
        confirmLabel="Revocar"
        loading={working}
        loadingLabel="Revocando rol..."
        onConfirm={handleRevoke}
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
