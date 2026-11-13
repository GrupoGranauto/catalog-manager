"use client";

import { RotateCcw, UserMinus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import LoadingButton from "@/components/ui/LoadingButton";
import { btnSmall } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { useSubmitGuard } from "@/lib/useGuardedAction";

interface VendorStatusToggleProps {
  catalogId: string;
  registroId: string;
  estatus: boolean;
  fechaBaja: string | null;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function VendorStatusToggle({
  catalogId,
  registroId,
  estatus,
  fechaBaja,
}: VendorStatusToggleProps) {
  const router = useRouter();

  const [showForm, setShowForm] = useState(false);
  const [fecha, setFecha] = useState(
    new Date().toISOString().slice(0, 10)
  );
  const [saving, setSaving] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);

  async function updateStatus(payload: {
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
        const errorData = await response.json();
        throw new Error(errorData.detail || "No se pudo actualizar el estado");
      }

      setShowForm(false);
      router.refresh();

    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      submitGuard.finish();
      setSaving(false);
    }
  }

  if (!estatus) {
    return (
      <div>
        <button
          type="button"
          onClick={() => updateStatus({ ESTATUS: true, FECHA_BAJA: null })}
          disabled={saving}
          aria-busy={saving || undefined}
          title={
            saving
              ? "Reactivando..."
              : `Reactivar (inactivo${fechaBaja ? ` desde ${fechaBaja}` : ""})`
          }
          aria-label="Reactivar"
          className="inline-flex h-8 min-w-8 items-center justify-center gap-1.5 rounded-lg border border-line px-2 text-xs font-semibold text-success transition hover:border-success/40 hover:bg-success-soft disabled:cursor-not-allowed disabled:opacity-50 lg:px-3"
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
        title="Dar de baja"
        aria-label="Dar de baja"
        className="inline-flex h-8 min-w-8 items-center justify-center gap-1.5 rounded-lg border border-line px-2 text-xs font-semibold text-danger transition hover:border-danger/40 hover:bg-danger-soft lg:px-3"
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

      {error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}
