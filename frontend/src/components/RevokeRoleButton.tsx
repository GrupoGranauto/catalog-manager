"use client";

import { UserMinus } from "lucide-react";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import LoadingButton from "@/components/ui/LoadingButton";
import { parseApiError } from "@/lib/accessAdmin";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";
import { useAuth } from "@/context/AuthContext";

interface RevokeRoleButtonProps {
  usuarioOrganizacionId: string;
  usuarioId: string;
  rol: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Revocar un rol. El dialogo se queda abierto con el loader «Revocando rol...» mientras dura la solicitud real y la recarga; si falla, el motivo real queda en el dialogo.
export default function RevokeRoleButton({
  usuarioOrganizacionId,
  usuarioId,
  rol,
}: RevokeRoleButtonProps) {
  const { appUser } = useAuth();
  // A otro ADMIN solo lo degrada un SUPER_ADMIN (el backend lo vuelve a comprobar).
  const locked = rol === "ADMIN" && !appUser?.is_super_admin && appUser?.usuario_id !== usuarioId;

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

  if (locked) {
    return <p className="text-xs text-muted">Solo SUPER_ADMIN</p>;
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
          <Alert tone="danger">
            {error}
          </Alert>
        )}
      </ConfirmDialog>
    </div>
  );
}
