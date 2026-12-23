"use client";

import { RotateCcw, UserMinus } from "lucide-react";
import { useState } from "react";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import Alert from "@/components/ui/Alert";
import LoadingButton from "@/components/ui/LoadingButton";
import Modal from "@/components/ui/Modal";
import { RowMenuItem } from "@/components/ui/RowActionsMenu";
import RowMenuFeedback from "@/components/ui/RowMenuFeedback";
import { btnRowDanger, btnRowSuccess, btnSmall } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { todayHermosillo } from "@/lib/catalogVigencia";
import { usePublishRowActionFeedback } from "@/lib/rowActionFeedback";
import { recordLockKey, runWithRowLock, useRowLocked } from "@/lib/rowActionLock";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useVisibleDataStale, whenVisibleDataSettled } from "@/lib/visibleData";
import { userDetail } from "@/lib/friendlyMessages";

interface VendorStatusToggleProps {
  catalogId: string;
  registroId: string;
  // La recarga es de la TABLA, no de la fila: si la fila se desmonta (paginar y volver) el turno sigue tomado hasta ver los datos nuevos.
  refreshAndWait: () => Promise<void>;
  estatus: boolean;
  fechaBaja: string | null;
  // Dentro de un RowActionsMenu: el disparador es un ítem del menú; la fecha de baja se pide en un diálogo con los mismos controles y la misma llamada.
  asMenuItem?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function VendorStatusToggle({
  catalogId,
  registroId,
  estatus,
  fechaBaja,
  refreshAndWait,
  asMenuItem = false,
}: VendorStatusToggleProps) {

  const [showForm, setShowForm] = useState(false);
  const [fecha, setFecha] = useState(todayHermosillo());
  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);

  // Turno SÍNCRONO por entidad antes de la petición: la tarjeta móvil y la tabla no pueden enviarla a la vez (ver lib/rowActionLock).
  // Dar de baja, reactivar y eliminar el registro comparten el turno del REGISTRO.
  async function updateStatus(payload: {
    ESTATUS: boolean;
    FECHA_BAJA: string | null;
  }) {
    await runWithRowLock(recordLockKey(catalogId, registroId), payload.ESTATUS ? "Reactivando..." : null, () => sendStatus(payload));
  }

  async function sendStatus(payload: {
    ESTATUS: boolean;
    FECHA_BAJA: string | null;
  }) {
    if (!submitGuard.tryStart()) {
      return;
    }

    setSaving(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/records/${registroId}`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );

      if (!response.ok) {
        const errorData = (await response.json().catch(() => null)) as { detail?: unknown } | null;

        throw new Error(userDetail(errorData?.detail, "No se pudo actualizar el estado"));
      }

      setShowForm(false);
      await refreshAndWait();
      await whenVisibleDataSettled(catalogId);

    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  // Dentro de un menú el progreso y el error de «Reactivar» (que no abre diálogo) se dibujan FUERA del panel oculto, junto al disparador ⋮ (RowMenuFeedback). El error de «Dar de baja» sigue
  // dentro de su diálogo. El estado se comparte por entidad: la tarjeta móvil y la tabla no divergen y la variante hermana también bloquea la acción mientras hay una operación en curso.
  const feedbackKey = `vendor-status:${catalogId}:${registroId}`;
  const shared = usePublishRowActionFeedback(
    feedbackKey,
    asMenuItem,
    saving && !estatus ? "Reactivando..." : null,
    error && !showForm ? error : null
  );
  const rowLocked = useRowLocked(recordLockKey(catalogId, registroId));
  const stale = useVisibleDataStale(catalogId);
  const locked = rowLocked || stale;
  const menuBusy = saving || Boolean(shared.pending) || locked;

  if (asMenuItem) {
    return (
      <div role="none">
        {estatus ? (
          <RowMenuItem icon={UserMinus} danger disabled={menuBusy} onSelect={() => setShowForm(true)}>
            Dar de baja
          </RowMenuItem>
        ) : (
          <RowMenuItem
            icon={RotateCcw}
            disabled={menuBusy}
            onSelect={() => void updateStatus({ ESTATUS: true, FECHA_BAJA: null })}
          >
            {saving ? "Reactivando..." : "Reactivar"}
          </RowMenuItem>
        )}

        <Modal open={showForm && estatus} title="Dar de baja" busy={saving} onClose={() => setShowForm(false)}>
          <div className="flex flex-col gap-3 whitespace-normal">
            <label className="text-sm font-medium text-ink">
              Fecha de baja
              <input
                type="date"
                value={fecha}
                disabled={saving}
                onChange={(e) => setFecha(e.target.value)}
                className="mt-1.5 block rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
              />
            </label>

            <div className="flex gap-2">
              <LoadingButton
                variant="dangerSolid"
                className={btnSmall}
                loading={saving}
                loadingLabel="Guardando..."
                onClick={() => updateStatus({ ESTATUS: false, FECHA_BAJA: fecha })}
              >
                Confirmar
              </LoadingButton>

              <button
                type="button"
                onClick={() => setShowForm(false)}
                disabled={saving}
                className="min-h-8 rounded-md border border-line-strong px-3 text-[13px] font-medium text-ink transition-colors duration-100 hover:bg-hover disabled:cursor-not-allowed disabled:opacity-50"
              >
                Cancelar
              </button>
            </div>

            {error && <Alert tone="danger">{error}</Alert>}
          </div>
        </Modal>

        <RowMenuFeedback feedbackKey={feedbackKey} lock={{ key: recordLockKey(catalogId, registroId), progress: "Reactivando..." }} />
      </div>
    );
  }

  if (!estatus) {
    return (
      <div>
        <button
          type="button"
          onClick={() => updateStatus({ ESTATUS: true, FECHA_BAJA: null })}
          disabled={saving}
          aria-busy={saving || undefined}
          data-tooltip={
            saving
              ? "Reactivando..."
              : `Reactivar (inactivo${fechaBaja ? ` desde ${fechaBaja}` : ""})`
          }
          aria-label="Reactivar"
          className={btnRowSuccess}
        >
          {saving ? <AutoInsightsLoader size="sm" decorative /> : <RotateCcw className="h-4 w-4" aria-hidden="true" />}
          <span className="hidden lg:inline">
            {saving ? "Reactivando..." : "Reactivar"}
          </span>
        </button>

        {error && (
          <p role="alert" className="mt-1 max-w-[12rem] whitespace-normal text-xs text-danger">
            {error}
          </p>
        )}
      </div>
    );
  }

  if (!showForm) {
    return (
      <button
        type="button"
        onClick={() => setShowForm(true)}
        data-tooltip="Dar de baja"
        aria-label="Dar de baja"
        className={btnRowDanger}
      >
        <UserMinus className="h-4 w-4" aria-hidden="true" />
        <span className="hidden lg:inline">Dar de baja</span>
      </button>
    );
  }

  return (
    <div className="flex flex-col gap-2 whitespace-normal">
      <input
        type="date"
        value={fecha}
        disabled={saving}
        onChange={(e) => setFecha(e.target.value)}
        aria-label="Fecha de baja"
        className="rounded-lg border border-line bg-surface px-2 py-1 text-xs text-ink outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
      />

      <div className="flex gap-2">
        <LoadingButton
          variant="dangerSolid"
          className={btnSmall}
          loading={saving}
          loadingLabel="Guardando..."
          onClick={() => updateStatus({ ESTATUS: false, FECHA_BAJA: fecha })}
        >
          Confirmar
        </LoadingButton>

        <button
          type="button"
          onClick={() => setShowForm(false)}
          disabled={saving}
          className="min-h-8 rounded-md border border-line-strong px-3 text-[13px] font-medium text-ink transition-colors duration-100 hover:bg-hover disabled:cursor-not-allowed disabled:opacity-50"
        >
          Cancelar
        </button>
      </div>

      {error && <p role="alert" className="text-xs text-danger">{error}</p>}
    </div>
  );
}
