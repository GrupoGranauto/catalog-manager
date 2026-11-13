"use client";

import { RotateCcw } from "lucide-react";
import { usePathname } from "next/navigation";
import { useState } from "react";

import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";
import LoadingButton from "@/components/ui/LoadingButton";
import { btnSmall } from "@/components/ui/buttons";
import { errorMessage } from "@/lib/asyncAction";
import { authFetch } from "@/lib/authFetch";
import { reactivateCatalog } from "@/lib/catalogReactivation";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";

interface ReactivateCatalogButtonProps {
  catalogId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function ReactivateCatalogButton({
  catalogId,
}: ReactivateCatalogButtonProps) {
  const { orgId: organizationId } = parseShellPath(usePathname());
  const { refreshCatalogs } = useShell();

  // Una sola solicitud activa y el loader sigue hasta que la lista nueva llega del servidor.
  const { run, busy } = useGuardedAction();
  const { refresh, refreshing } = useRefreshPending();
  const working = busy || refreshing;

  const [error, setError] = useState<string | null>(null);

  async function handleReactivate() {
    setError(null);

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
      setError(errorMessage(outcome.error));
    } else if (outcome.status === "done") {
      refresh();
    }
  }

  return (
    <div>
      <LoadingButton
        variant="secondary"
        className={`${btnSmall} text-success hover:border-success-border hover:bg-success-soft`}
        loading={working}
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
