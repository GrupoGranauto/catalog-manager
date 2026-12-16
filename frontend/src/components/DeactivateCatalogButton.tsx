"use client";

import { Trash2 } from "lucide-react";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import LoadingButton from "@/components/ui/LoadingButton";
import { referenceFailureCode, referenceFailureMessage } from "@/lib/referenceFields";
import { RowMenuItem } from "@/components/ui/RowActionsMenu";
import RowMenuFeedback from "@/components/ui/RowMenuFeedback";
import { btnSmall } from "@/components/ui/buttons";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { usePublishRowActionFeedback } from "@/lib/rowActionFeedback";
import { catalogLockKey, runWithRowLock, useRowLocked } from "@/lib/rowActionLock";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";

interface DeactivateCatalogButtonProps {
  catalogId: string;
  // Dentro de un RowActionsMenu: el disparador es un ítem del menú (misma confirmación, mismos textos, misma llamada).
  asMenuItem?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Desactivar un catalogo. El dialogo de confirmacion se queda abierto con el loader «Desactivando catálogo...» mientras dura la solicitud real y la recarga de la lista (sin cerrarse, sin doble
// confirmacion). Si falla, el loader se quita y el motivo real queda visible en el dialogo. No se muestra exito antes de la respuesta 2xx.
export default function DeactivateCatalogButton({
  catalogId,
  asMenuItem = false,
}: DeactivateCatalogButtonProps) {
  const { run, busy } = useGuardedAction();
  const { refresh, refreshing } = useRefreshPending();
  const working = busy || refreshing;

  const [error, setError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [completed, setCompleted] = useState(false);
  const finished = completed && !working;
  const dialogOpen = confirmOpen && !finished;
  const locked = useRowLocked(catalogLockKey(catalogId));
  // En un menú, el error posterior al diálogo se dibuja FUERA del panel oculto (RowMenuFeedback); el diálogo ya muestra el progreso.
  usePublishRowActionFeedback(`deactivate:${catalogId}`, asMenuItem, null, error && !dialogOpen ? error : null);

  // Turno SÍNCRONO por entidad antes de la petición: la tarjeta móvil y la tabla no pueden enviarla a la vez (ver lib/rowActionLock).
  async function handleDeactivate() {
    await runWithRowLock(catalogLockKey(catalogId), null, sendDeactivation);
  }

  async function sendDeactivation() {
    setCompleted(false);
    setError(null);

    const outcome = await run(async () => {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}`, { method: "DELETE" });

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);
        let message = referenceFailureMessage(errorData, "No se pudo desactivar el catálogo");

        // CAT-LOOKUP: un catalogo referenciado por otros no se desactiva. Se indica cuantos campos lo referencian (solo el conteo: los nombres de catalogos ajenos no se revelan aqui).
        if (referenceFailureCode(errorData) === "REFERENCE_IN_USE") {
          const count = await authFetch(`${API_URL}/catalogs/${catalogId}/references`).then(async (reply) => (reply.ok ? ((await reply.json()) as { total?: number }).total ?? null : null)).catch(() => null);

          message = count ? `${message} ${count === 1 ? "Lo referencia 1 campo" : `Lo referencian ${count} campos`} de otros catálogos.` : message;
        }

        throw new Error(message);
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
        <LoadingButton
          variant="danger"
          className={btnSmall}
          disabled={working}
          onClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            setCompleted(false);
            setError(null);
            setConfirmOpen(true);
          }}
        >
          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
          Eliminar
        </LoadingButton>
      )}

      {asMenuItem && <RowMenuFeedback feedbackKey={`deactivate:${catalogId}`} />}

      {error && !dialogOpen && !asMenuItem && (
        <p role="alert" className="mt-1 text-xs text-danger">
          {error}
        </p>
      )}

      <ConfirmDialog
        open={dialogOpen}
        title="Desactivar catálogo"
        description="¿Desactivar este catálogo? No se borra la tabla física ni sus datos en BigQuery, solo deja de verse en la app. Podrás reactivarlo después desde Catálogos inactivos."
        confirmLabel="Desactivar"
        loading={working}
        loadingLabel="Desactivando catálogo..."
        onConfirm={handleDeactivate}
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
