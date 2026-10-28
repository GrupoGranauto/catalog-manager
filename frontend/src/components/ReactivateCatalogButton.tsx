"use client";

import { RotateCcw } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";

import { parseShellPath } from "@/components/shell/routes";
import { useShell } from "@/components/shell/ShellContext";
import { authFetch } from "@/lib/authFetch";
import { reactivateCatalog } from "@/lib/catalogReactivation";

interface ReactivateCatalogButtonProps {
  catalogId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function ReactivateCatalogButton({
  catalogId,
}: ReactivateCatalogButtonProps) {
  const router = useRouter();
  const { orgId: organizationId } = parseShellPath(usePathname());
  const { refreshCatalogs } = useShell();

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleReactivate() {
    setSaving(true);
    setError(null);

    try {
      // Tras la confirmación del backend se refresca el submenú lateral (una sola lectura); si falla la reactivación, el menú no se toca.
      await reactivateCatalog(
        () =>
          authFetch(`${API_URL}/catalogs/${catalogId}/reactivate`, {
            method: "POST",
          }),
        () => (organizationId ? refreshCatalogs(organizationId) : undefined)
      );

      router.refresh();

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );

    } finally {
      setSaving(false);
    }
  }

  return (
    <div>
      <button
        type="button"
        onClick={handleReactivate}
        disabled={saving}
        className="inline-flex items-center justify-center gap-2 whitespace-nowrap min-h-8 rounded-md border border-line-strong bg-surface px-3 text-[13px] font-medium text-success transition-colors duration-100 hover:border-success-border hover:bg-success-soft disabled:cursor-not-allowed disabled:opacity-50"
      >
        <RotateCcw
          className={`h-3.5 w-3.5 ${saving ? "animate-spin" : ""}`}
          aria-hidden="true"
        />
        {saving ? "Reactivando..." : "Reactivar"}
      </button>

      {error && (
        <p className="mt-1 text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
