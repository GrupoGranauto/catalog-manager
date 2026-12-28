"use client";

import { FileSpreadsheet, Loader2 } from "lucide-react";
import { useState } from "react";

import Alert from "@/components/ui/Alert";
import { btnRowSuccess } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { todayHermosillo } from "@/lib/catalogVigencia";
import { downloadBlob, safeFileName } from "@/lib/downloadFile";
import { readTemporalFailure } from "@/lib/temporalErrors";
import { useSubmitGuard } from "@/lib/useGuardedAction";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Exportacion rapida desde el listado: un clic, Excel, solo con el filtro predeterminado que fijo administracion (lo aplica el backend; los filtros personales y el
// ultimo filtro usado no intervienen). No incluye el historial.
export default function QuickExportButton({ catalogId, catalogName }: { catalogId: string; catalogName: string }) {
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitGuard = useSubmitGuard();

  async function handleDownload() {
    if (!submitGuard.tryStart()) {
      return;
    }

    setDownloading(true);
    setError(null);

    try {
      const response = await authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/export?format=xlsx&preset=default`);

      if (!response.ok) {
        throw new Error((await readTemporalFailure(response, "No se pudo exportar")).message);
      }

      downloadBlob(await response.blob(), `${safeFileName(catalogName)}_${todayHermosillo()}.xlsx`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      submitGuard.finish();
      setDownloading(false);
    }
  }

  return (
    <span className="relative inline-flex">
      <button
        type="button"
        onClick={() => void handleDownload()}
        disabled={downloading}
        aria-busy={downloading}
        aria-label={`Exportar ${catalogName} a Excel`}
        data-tooltip="Exportar a Excel (filtros predeterminados)"
        className={`${btnRowSuccess} lg:!px-1.5`}
        data-quick-export
      >
        {downloading ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />}
      </button>

      {error && (
        <Alert tone="danger" className="absolute right-0 top-full z-40 mt-2 w-72 text-left shadow-ai-2">
          {error}
        </Alert>
      )}
    </span>
  );
}
