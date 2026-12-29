"use client";

import { Trash2, X } from "lucide-react";
import { useState } from "react";

import Alert from "@/components/ui/Alert";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { RowMenuItem } from "@/components/ui/RowActionsMenu";
import { parseApiError } from "@/lib/accessAdmin";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { notifyDeletionRequestsChanged } from "@/lib/deletionRequestsBadge";
import { useRefreshPending, useSubmitGuard } from "@/lib/useGuardedAction";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

type Decision = "approve" | "reject";

// Decision de un SUPER_ADMIN sobre una solicitud de eliminacion de usuario (items del menu de la fila).
export default function UserDeletionActions({ userId, email }: { userId: string; email: string }) {
  const [decision, setDecision] = useState<Decision | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitGuard = useSubmitGuard();
  const { refresh, refreshing } = useRefreshPending();
  const approving = decision === "approve";

  function open(next: Decision) {
    setError(null);
    setDecision(next);
  }

  async function confirm() {
    if (!decision || !submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);

    try {
      const response = await authFetch(`${API_URL}/admin/user-deletion-requests/${encodeURIComponent(userId)}/${decision}`, { method: "POST" });

      if (!response.ok) {
        const body = await response.json().catch(() => null);

        throw new Error(parseApiError(response.status, body, "No se pudo resolver la solicitud.").message);
      }

      setDecision(null);
      notifyDeletionRequestsChanged();
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  return (
    <>
      <RowMenuItem icon={X} onSelect={() => open("reject")}>
        Rechazar
      </RowMenuItem>
      <RowMenuItem icon={Trash2} danger onSelect={() => open("approve")}>
        Aprobar eliminación
      </RowMenuItem>

      <ConfirmDialog
        open={decision !== null}
        tone={approving ? "danger" : "primary"}
        title={approving ? "Eliminar usuario definitivamente" : "Rechazar la eliminación"}
        description={
          approving
            ? `Se eliminarán la identidad, los accesos, las preferencias y la fotografía de ${email}. No se puede deshacer; la auditoría se conserva.`
            : `La solicitud se cancela y ${email} sigue desactivado.`
        }
        confirmLabel={approving ? "Eliminar definitivamente" : "Rechazar solicitud"}
        loading={saving || refreshing}
        loadingLabel={approving ? "Eliminando..." : "Rechazando..."}
        onConfirm={() => void confirm()}
        onCancel={() => setDecision(null)}
      >
        {error && <Alert tone="danger">{error}</Alert>}
      </ConfirmDialog>
    </>
  );
}
