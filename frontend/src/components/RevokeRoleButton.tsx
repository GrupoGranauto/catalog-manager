"use client";

import { UserMinus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import ConfirmDialog from "@/components/ui/ConfirmDialog";
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";

interface RevokeRoleButtonProps {
  usuarioOrganizacionId: string;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function RevokeRoleButton({
  usuarioOrganizacionId,
}: RevokeRoleButtonProps) {
  const router = useRouter();

  const [removing, setRemoving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [confirmOpen, setConfirmOpen] = useState(false);

  async function handleRevoke() {
    setConfirmOpen(false);
    setRemoving(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/users/roles/${usuarioOrganizacionId}`,
        { method: "DELETE" }
      );

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        throw new Error(
          parseApiError(response.status, errorData, "No se pudo revocar el rol").message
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
      setRemoving(false);
    }
  }

  return (
    <div>
      <button
        type="button"
        onClick={() => setConfirmOpen(true)}
        disabled={removing}
        className="inline-flex items-center gap-1.5 min-h-8 rounded-md border border-line-strong px-3 text-[13px] font-medium text-danger transition-colors duration-100 hover:border-danger-border hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50"
      >
        <UserMinus className="h-3.5 w-3.5" aria-hidden="true" />
        {removing ? "Revocando..." : "Revocar"}
      </button>

      {error && (
        <p className="mt-1 text-xs text-danger">{error}</p>
      )}

      <ConfirmDialog
        open={confirmOpen}
        title="Revocar rol"
        description="¿Revocar este rol? La persona perderá acceso a esta organización."
        confirmLabel="Revocar"
        onConfirm={handleRevoke}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}
