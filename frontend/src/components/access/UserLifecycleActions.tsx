"use client";

import { Ban, RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";

import Alert from "@/components/ui/Alert";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { RowMenuItem } from "@/components/ui/RowActionsMenu";
import { btnDanger, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { organizationCount, organizationCountLabel, type AccessUser } from "@/lib/accessAdmin";
import { notifyDeletionRequestsChanged } from "@/lib/deletionRequestsBadge";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { AccessApiError, deactivateAccessUser, reactivateAccessUser, requestAccessUserDeletion } from "@/services/access";

type Action = "reactivate" | "deactivate" | "delete";

const COPY: Record<Action, { menu: string; title: string; confirm: string; loading: string; done: string }> = {
  reactivate: { menu: "Reactivar usuario", title: "Reactivar usuario", confirm: "Reactivar", loading: "Reactivando...", done: "Usuario reactivado." },
  deactivate: { menu: "Desactivar usuario", title: "Desactivar usuario", confirm: "Desactivar", loading: "Desactivando...", done: "Usuario desactivado." },
  delete: { menu: "Solicitar eliminación", title: "Solicitar eliminación del usuario", confirm: "Solicitar eliminación", loading: "Solicitando...", done: "Eliminación solicitada: el usuario quedó desactivado." },
};

interface Props {
  user: AccessUser;
  onDone: (message: string) => void;
  // Dentro de un RowActionsMenu (lista de Accesos). Sin ella, botones (configuracion del usuario).
  asMenuItem?: boolean;
}

const ICONS = { reactivate: RotateCcw, deactivate: Ban, delete: Trash2 };

// Reactivar, desactivar y solicitar la eliminacion. Que acciones aparecen lo decide el backend (`puede_reactivar`, `puede_desactivar`, `puede_eliminar`), que las vuelve a comprobar.
export default function UserLifecycleActions({ user, onDone, asMenuItem = false }: Props) {
  const [action, setAction] = useState<Action | null>(null);
  const [confirmLastAdmin, setConfirmLastAdmin] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitGuard = useSubmitGuard();
  const available: Action[] = [...(user.puede_reactivar ? (["reactivate"] as const) : []), ...(user.puede_desactivar ? (["deactivate"] as const) : []), ...(user.puede_eliminar ? (["delete"] as const) : [])];

  function open(next: Action) {
    setError(null);
    setConfirmLastAdmin(false);
    setAction(next);
  }

  async function confirm() {
    if (!action || !submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);

    try {
      if (action === "reactivate") await reactivateAccessUser(user.usuario_id);
      else await (action === "delete" ? requestAccessUserDeletion : deactivateAccessUser)(user.usuario_id, confirmLastAdmin);
      setAction(null);

      if (action === "delete") notifyDeletionRequestsChanged();

      onDone(COPY[action].done);
    } catch (err) {
      if (err instanceof AccessApiError && err.requiresConfirmation) setConfirmLastAdmin(true);

      setError(err instanceof AccessApiError ? err.message : "Ocurrió un error inesperado.");
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  const total = user.organizaciones_total ?? organizationCount(user);

  return (
    <>
      {available.map((item) =>
        asMenuItem ? (
          <RowMenuItem key={item} icon={ICONS[item]} danger={item !== "reactivate"} onSelect={() => open(item)}>
            {COPY[item].menu}
          </RowMenuItem>
        ) : (
          <button key={item} type="button" onClick={() => open(item)} className={`${item === "reactivate" ? btnSecondary : btnDanger} ${btnSmall}`}>
            {COPY[item].menu}
          </button>
        )
      )}

      <ConfirmDialog
        open={action !== null}
        title={action ? COPY[action].title : ""}
        tone={action === "reactivate" ? "primary" : "danger"}
        description={
          <>
            <p>
              <strong className="text-ink">{user.nombre || user.email}</strong> ({user.email})
            </p>
            <p className="mt-2">
              {action === "reactivate"
                ? `El cambio es global: recupera el acceso a sus organizaciones (${organizationCountLabel(total)}) con los catálogos y permisos que tenía.`
                : `El cambio es global: pierde de inmediato el acceso a todas sus organizaciones (${organizationCountLabel(total)}), también en las sesiones que ya tenga abiertas.`}
            </p>
            {action === "delete" && <p className="mt-2">La eliminación definitiva queda pendiente de la aprobación de un SUPER_ADMIN.</p>}
          </>
        }
        confirmLabel={confirmLastAdmin ? "Confirmar de todas formas" : action ? COPY[action].confirm : ""}
        loading={saving}
        loadingLabel={action ? COPY[action].loading : undefined}
        onConfirm={() => void confirm()}
        onCancel={() => setAction(null)}
      >
        {error && <Alert tone={confirmLastAdmin ? "warning" : "danger"}>{error}</Alert>}
      </ConfirmDialog>
    </>
  );
}
