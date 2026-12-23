"use client";

import { Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { btnIconDanger } from "@/components/ui/buttons";
import { RowMenuItem } from "@/components/ui/RowActionsMenu";
import RowMenuFeedback from "@/components/ui/RowMenuFeedback";
import { authFetch } from "@/lib/authFetch";
import { submitFieldDelete } from "@/lib/fieldEdit";
import { usePublishRowActionFeedback } from "@/lib/rowActionFeedback";
import { useRefreshAndWait } from "@/lib/useGuardedAction";
import { fieldLockKey, runWithRowLock, useRowLocked } from "@/lib/rowActionLock";
import { TABLE_CHANGED_EVENT } from "@/lib/tableSync";
import { markVisibleDataFresh, markVisibleDataPending, useVisibleDataStale } from "@/lib/visibleData";
import Alert from "@/components/ui/Alert";

interface DeleteCatalogFieldButtonProps {
  catalogId: string;
  campoId: string;
  // Dentro de un RowActionsMenu: el disparador es un ítem del menú (misma confirmación, mismos textos, misma llamada).
  asMenuItem?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Eliminar un campo. La pantalla de campos no dibuja este boton para un campo protegido (imageProtection.ts); el backend rechaza igual con 409. El dialogo de confirmacion se queda abierto
// con el loader «Eliminando campo...» mientras dura la solicitud real (sin cerrarse, sin doble confirmacion) y si falla muestra el error ahi mismo: no se muestra exito antes del backend.
export default function DeleteCatalogFieldButton({
  catalogId,
  campoId,
  asMenuItem = false,
}: DeleteCatalogFieldButtonProps) {
  const refreshAndWait = useRefreshAndWait();

  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const rowLocked = useRowLocked(fieldLockKey(catalogId, campoId));
  // El campo ya se elimino pero la lista no llego a tiempo: sigue bloqueado, en la tabla y en la tarjeta, hasta que la lista nueva lo quita.
  const staleKey = `campo:${fieldLockKey(catalogId, campoId)}`;
  const stale = useVisibleDataStale(staleKey);
  const locked = rowLocked || stale;
  useEffect(() => () => markVisibleDataFresh(staleKey), [staleKey]);
  // En un menú, el error posterior al diálogo se dibuja FUERA del panel oculto (RowMenuFeedback); el diálogo ya muestra el progreso.
  usePublishRowActionFeedback(`delete-field:${catalogId}:${campoId}`, asMenuItem, null, error && !confirmOpen ? error : null);
  // Una segunda confirmacion (doble clic) no arranca otra solicitud.
  const busy = useRef(false);

  // Turno SÍNCRONO por entidad antes de la petición: la tarjeta móvil y la tabla no pueden enviarla a la vez (ver lib/rowActionLock).
  async function handleDelete() {
    await runWithRowLock(fieldLockKey(catalogId, campoId), null, sendDeletion);
  }

  async function sendDeletion() {
    if (busy.current) {
      return;
    }

    busy.current = true;
    setDeleting(true);
    setError(null);

    try {
      const result = await submitFieldDelete(() => authFetch(`${API_URL}/catalogs/${catalogId}/fields/${campoId}`, { method: "DELETE" }));

      if (result.outcome === "deleted") {
        setConfirmOpen(false);
        const refreshed = refreshAndWait();
        window.dispatchEvent(new Event(TABLE_CHANGED_EVENT));       // la estructura cambio: la pantalla Campos vuelve a leer el estado de la tabla

        // El turno del campo no se suelta hasta ver la lista nueva; la espera es acotada.
        if (!(await refreshed)) {
          markVisibleDataPending(staleKey);
          setError("El campo se eliminó, pero la lista no se actualizó a tiempo. Recarga la página.");
        }

        return;
      }

      // Error: se cierra el loader, no hay exito y el mensaje real queda visible (en el dialogo y junto al boton) para reintentar o cancelar.
      setError(result.message);
    } finally {
      busy.current = false;
      setDeleting(false);
    }
  }

  function handleCancel() {
    setConfirmOpen(false);
  }

  return (
    <div role={asMenuItem ? "none" : undefined}>
      {asMenuItem ? (
        <RowMenuItem
          icon={Trash2}
          danger
          disabled={deleting || locked}
          onSelect={() => {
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
            setError(null);
            setConfirmOpen(true);
          }}
          disabled={deleting}
          data-tooltip={deleting ? "Eliminando campo..." : "Eliminar campo"}
          aria-label="Eliminar campo"
          className={btnIconDanger}
        >
          <Trash2
            className={`h-4 w-4 ${deleting ? "animate-pulse" : ""}`}
            aria-hidden="true"
          />
        </button>
      )}

      {asMenuItem && <RowMenuFeedback feedbackKey={`delete-field:${catalogId}:${campoId}`} />}

      {error && !confirmOpen && !asMenuItem && (
        <p role="alert" className="mt-1 max-w-[12rem] whitespace-normal text-xs text-danger">
          {error}
        </p>
      )}

      <ConfirmDialog
        open={confirmOpen}
        title="Eliminar campo"
        description="¿Seguro que deseas eliminar este campo? No se borra la columna física en BigQuery, solo deja de usarse en la app."
        confirmLabel="Eliminar"
        confirmIcon={<Trash2 className="h-4 w-4" aria-hidden="true" />}
        loading={deleting}
        loadingLabel="Eliminando campo..."
        onConfirm={handleDelete}
        onCancel={handleCancel}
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
