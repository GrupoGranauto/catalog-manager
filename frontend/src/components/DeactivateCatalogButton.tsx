"use client";

import { Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { btnDanger, btnSmall } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";

interface DeactivateCatalogButtonProps {
  catalogId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function DeactivateCatalogButton({
  catalogId,
}: DeactivateCatalogButtonProps) {
  const router = useRouter();

  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [confirmOpen, setConfirmOpen] = useState(false);

  async function handleDeactivate() {
    setConfirmOpen(false);
    setDeleting(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}`,
        {
          method: "DELETE",
        }
      );

      if (!response.ok) {
        const errorData = await response.json();

        throw new Error(
          errorData.detail || "No se pudo desactivar el catálogo"
        );
      }

      router.refresh();

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );

    } finally {
      setDeleting(false);
    }
  }

  return (
    <div>
      <button
        type="button"
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          setConfirmOpen(true);
        }}
        disabled={deleting}
        className={`${btnDanger} ${btnSmall}`}
      >
        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
        {deleting ? "Eliminando..." : "Eliminar"}
      </button>

      {error && (
        <p className="mt-1 text-xs text-danger">
          {error}
        </p>
      )}

      <ConfirmDialog
        open={confirmOpen}
        title="Desactivar catálogo"
        description="¿Desactivar este catálogo? No se borra la tabla física ni sus datos en BigQuery, solo deja de verse en la app. Podrás reactivarlo después desde Catálogos inactivos."
        confirmLabel="Desactivar"
        onConfirm={handleDeactivate}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}
