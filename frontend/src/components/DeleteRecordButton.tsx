"use client";

import { Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { authFetch } from "@/lib/authFetch";

interface DeleteRecordButtonProps {
  catalogId: string;
  registroId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function DeleteRecordButton({
  catalogId,
  registroId,
}: DeleteRecordButtonProps) {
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
        `${API_URL}/catalogs/${catalogId}/records/${registroId}`,
        {
          method: "DELETE",
        }
      );

      if (!response.ok) {
        const errorData = await response.json();

        throw new Error(
          errorData.detail ||
            "No se pudo eliminar el registro"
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
        onClick={() => setConfirmOpen(true)}
        disabled={deleting}
        title={deleting ? "Eliminando..." : "Eliminar registro"}
        aria-label="Eliminar registro"
        className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-line text-danger transition hover:border-danger/40 hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50"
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
        title="Eliminar registro"
        description="¿Seguro que deseas eliminar este registro?"
        confirmLabel="Eliminar"
        onConfirm={handleDelete}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}