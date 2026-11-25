"use client";

import { RefreshCw, RotateCcw } from "lucide-react";
import { usePathname } from "next/navigation";
import { useEffect } from "react";

import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";
import LoadingButton from "@/components/ui/LoadingButton";
import { btnSmall } from "@/components/ui/buttons";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { reactivateCatalog } from "@/lib/catalogReactivation";
import {
  REACTIVATING,
  confirmListVersion,
  mountReactivationInstance,
  reactivationFeedbackKey,
  runCatalogReactivation,
  useAwaitingList,
  type ReactivationSend,
} from "@/lib/catalogReactivationHold";
import { useRowActionFeedback } from "@/lib/rowActionFeedback";
import { catalogLockKey, useRowLocked, useRowLockProgress } from "@/lib/rowActionLock";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";

interface ReactivateCatalogButtonProps {
  catalogId: string;
  // Versión de la fila según la ÚLTIMA lectura de la lista (`fecha_actualizacion`): si cambia y la fila sigue en la lista, el estado «reactivado, actualizando» ya no aplica.
  listVersion?: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function ReactivateCatalogButton({
  catalogId,
  listVersion = "",
}: ReactivateCatalogButtonProps) {
  const { orgId: organizationId } = parseShellPath(usePathname());
  const { refreshCatalogs } = useShell();

  // Una sola solicitud activa y el loader sigue hasta que la lista nueva llega del servidor.
  const { run, busy } = useGuardedAction();
  const { refresh, refreshing } = useRefreshPending();
  const working = busy || refreshing;

  // La tarjeta móvil y la tabla muestran el MISMO estado del catálogo (no el local de la instancia que actuó): turno en curso, error y «reactivado, falta la lista nueva».
  const locked = useRowLocked(catalogLockKey(catalogId));
  const reactivating = useRowLockProgress(catalogLockKey(catalogId)) === REACTIVATING;
  const awaitingList = useAwaitingList(catalogId);
  const { error } = useRowActionFeedback(reactivationFeedbackKey(catalogId));

  useEffect(() => mountReactivationInstance(catalogId), [catalogId]);

  useEffect(() => {
    confirmListVersion(catalogId, listVersion);
  }, [catalogId, listVersion]);

  // Turno SÍNCRONO por catálogo antes de la petición, retenido hasta que la lista confirme el cambio (ver lib/catalogReactivationHold).
  async function handleReactivate() {
    await runCatalogReactivation({ catalogId, listVersion, send: sendReactivation, onConfirmed: refresh });
  }

  async function sendReactivation(): Promise<ReactivationSend> {
    // Tras la confirmación del backend se refresca el submenú lateral (una sola lectura); si falla la reactivación, el menú no se toca.
    const outcome = await run(() =>
      reactivateCatalog(
        () =>
          authFetch(`${API_URL}/catalogs/${catalogId}/reactivate`, {
            method: "POST",
          }),
        () => (organizationId ? refreshCatalogs(organizationId) : undefined)
      )
    );

    if (outcome.status === "failed") {
      return { status: "failed", message: errorMessage(outcome.error) };
    }

    return outcome.status === "done" ? { status: "confirmed" } : { status: "ignored" };
  }

  // El backend ya confirmó la reactivación pero esta lista todavía es la anterior: no se ofrece repetirla ni se presenta como error. «Actualizar lista» solo vuelve a leer.
  if (awaitingList) {
    return (
      <div>
        <p role="status" aria-live="polite" className="max-w-56 whitespace-normal text-xs text-success">
          Catálogo reactivado. Actualizando la lista...
        </p>

        <LoadingButton variant="secondary" className={`${btnSmall} mt-1`} loading={refreshing} loadingLabel="Actualizando..." onClick={refresh}>
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          Actualizar lista
        </LoadingButton>
      </div>
    );
  }

  return (
    <div>
      <LoadingButton
        variant="secondary"
        className={`${btnSmall} text-success hover:border-success-border hover:bg-success-soft`}
        loading={working || reactivating}
        disabled={locked}
        loadingLabel="Reactivando..."
        onClick={handleReactivate}
      >
        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
        Reactivar
      </LoadingButton>

      {error && (
        <p role="alert" className="mt-1 text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
