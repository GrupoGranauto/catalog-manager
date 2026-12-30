"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { authFetch } from "@/lib/authFetch";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const FAILURE = "No se pudo activar la conservación de registros dados de baja.";

// La misma casilla de «Nuevo catálogo», para un catálogo que ya existe. No se puede desactivar: por eso se confirma antes.
export default function EnableRetentionOption({ catalogId }: { catalogId: string }) {
  const router = useRouter();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function enable() {
    setWorking(true);
    setError(null);

    try {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/retention`, { method: "POST" });

      if (!response.ok) {
        const data = await response.json().catch(() => null);
        const detail = data?.detail;

        throw new Error((typeof detail === "string" ? detail : detail?.message) || FAILURE);
      }

      router.refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : FAILURE);
    } finally {
      setWorking(false);
      setConfirmOpen(false);
    }
  }

  return (
    <div data-retention-option className="mt-4">
      <div className="flex items-center gap-2">
        <input
          id="conserva_bajas"
          type="checkbox"
          checked={confirmOpen || working}
          disabled={working}
          onChange={() => setConfirmOpen(true)}
          className="h-4 w-4 rounded border-line accent-primary"
        />
        <label htmlFor="conserva_bajas" className="text-sm font-medium text-ink">
          Conservar registros dados de baja
        </label>
      </div>
      <p className="mt-1 text-xs text-muted">
        Necesario para declarar una llave de referencia. Al eliminar un registro quedará inactivo en lugar de borrarse. No se puede desactivar.
      </p>
      {error && (
        <p role="alert" className="mt-1 text-sm text-danger">
          {error}
        </p>
      )}

      <ConfirmDialog
        open={confirmOpen}
        title="Conservar registros dados de baja"
        description="Desde ahora los registros de este catálogo se darán de baja en lugar de borrarse, y no podrás desactivarlo. Hazlo cuando nadie esté capturando en él."
        confirmLabel="Activar"
        tone="primary"
        loading={working}
        loadingLabel="Activando..."
        onConfirm={enable}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}
