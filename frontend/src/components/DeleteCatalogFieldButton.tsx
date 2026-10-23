"use client";

import { Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { btnIconDanger } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { TABLE_CHANGED_EVENT } from "@/lib/tableSync";

interface DeleteCatalogFieldButtonProps {
  catalogId: string;
  campoId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function DeleteCatalogFieldButton({
  catalogId,
  campoId,
}: DeleteCatalogFieldButtonProps) {
  const router = useRouter();

  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [confirmOpen, setConfirmOpen] = useState(false);

  async function handleDelete() {
    setConfirmOpen(false);
    setDeleting(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/fields/${campoId}`,
        {
          method: "DELETE",
        }
      );

      if (!response.ok) {
        const errorData = await response.json();

        throw new Error(
          errorData.detail || "No se pudo eliminar el campo"
        );
      }

      router.refresh();
    window.dispatchEvent(new Event(TABLE_CHANGED_EVENT));       // la estructura cambio: la pantalla Campos vuelve a leer el estado de la tabla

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
        onClick={() => setConfirmOpen(true)}
        disabled={deleting}
        title={deleting ? "Eliminando..." : "Eliminar campo"}
        aria-label="Eliminar campo"
        className={btnIconDanger}
      >
        <Trash2
          className={`h-4 w-4 ${deleting ? "animate-pulse" : ""}`}
          aria-hidden="true"
        />
      </button>

      {error && (
        <p role="alert" className="mt-1 max-w-[12rem] whitespace-normal text-xs text-danger">
          {error}
        </p>
      )}

      <ConfirmDialog
        open={confirmOpen}
        title="Eliminar campo"
        description="¿Seguro que deseas eliminar este campo? No se borra la columna física en BigQuery, solo deja de usarse en la app."
        confirmLabel="Eliminar"
        onConfirm={handleDelete}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}
