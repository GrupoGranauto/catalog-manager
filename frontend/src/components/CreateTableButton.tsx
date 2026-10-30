"use client";

import { Database, RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { TABLE_CHANGED_EVENT } from "@/lib/tableSync";

interface CreateTableButtonProps {
  catalogId: string;
  tableExists?: boolean;
  variant?: "primary" | "secondary";
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function CreateTableButton({
  catalogId,
  tableExists = false,
  variant = "primary",
}: CreateTableButtonProps) {
  const router = useRouter();

  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  async function handleCreate() {
    setCreating(true);
    setError(null);
    setMessage(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/create-table`,
        {
          method: "POST",
        }
      );

      const data = await response.json();

      if (!response.ok) {
        throw new Error(
          data.detail ||
            "No se pudo crear/actualizar la tabla física"
        );
      }

      const viewLabels: Record<string, string> = { created: "creada", updated: "actualizada", dropped: "eliminada" };
      const viewNote = data.view && viewLabels[data.view.action] ? ` · Vista de campos calculados ${viewLabels[data.view.action]}` : "";

      setMessage(
        (data.added_columns && data.added_columns.length > 0
          ? `${data.message}: ${data.added_columns.join(", ")}`
          : data.message) + viewNote
      );

      router.refresh();
      window.dispatchEvent(new Event(TABLE_CHANGED_EVENT));       // la pantalla Campos vuelve a leer el estado real de la tabla

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );
    } finally {
      setCreating(false);
    }
  }

  const Icon = tableExists ? RefreshCw : Database;

  return (
    <div>
      <button
        type="button"
        onClick={handleCreate}
        disabled={creating}
        className={variant === "primary" ? btnPrimary : btnSecondary}
      >
        <Icon
          className={`h-4 w-4 ${creating ? "animate-spin" : ""}`}
          aria-hidden="true"
        />
        {creating
          ? tableExists
            ? "Actualizando tabla..."
            : "Creando tabla..."
          : tableExists
            ? "Actualizar tabla"
            : "Crear tabla física"}
      </button>

      {message && (
        <p className="mt-2 max-w-md whitespace-normal text-sm text-success">
          {message}
        </p>
      )}

      {error && (
        <p className="mt-2 max-w-md whitespace-normal text-sm text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
