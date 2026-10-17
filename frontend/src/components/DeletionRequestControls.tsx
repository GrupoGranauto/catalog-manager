"use client";

import { Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import Badge from "@/components/ui/Badge";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import {
  btnDanger,
  btnDangerSolid,
  btnSecondary,
  btnSmall,
} from "@/components/ui/buttons";
import { useAuth } from "@/context/AuthContext";
import { authFetch } from "@/lib/authFetch";

interface DeletionRequestControlsProps {
  catalogId: string;
  catalogName: string;
  borradoSolicitado: boolean;
  solicitadoPor: string | null;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function DeletionRequestControls({
  catalogId,
  catalogName,
  borradoSolicitado,
  solicitadoPor,
}: DeletionRequestControlsProps) {
  const router = useRouter();
  const { appUser } = useAuth();

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [requestOpen, setRequestOpen] = useState(false);
  const [approveOpen, setApproveOpen] = useState(false);
  const [deleteFromBigQuery, setDeleteFromBigQuery] = useState(false);
  const [typedName, setTypedName] = useState("");

  async function handleRequest() {
    setRequestOpen(false);
    setBusy(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/request-deletion`,
        { method: "POST" }
      );

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || "No se pudo enviar la solicitud");
      }

      router.refresh();

    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      setBusy(false);
    }
  }

  function openApprove() {
    setDeleteFromBigQuery(false);
    setTypedName("");
    setApproveOpen(true);
  }

  // Solo se ejecuta si el nombre escrito coincide exactamente (el botón del
  // diálogo permanece deshabilitado mientras no coincida).
  async function handleApprove() {
    if (typedName !== catalogName) {
      return;
    }

    setApproveOpen(false);
    setBusy(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/approve-deletion`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            delete_physical_table: deleteFromBigQuery,
          }),
        }
      );

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || "No se pudo completar el borrado");
      }

      router.refresh();

    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      setBusy(false);
    }
  }

  async function handleReject() {
    setBusy(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/deletion-request`,
        { method: "DELETE" }
      );

      if (!response.ok) {
        const errorData = await response.json();
        throw new Error(errorData.detail || "No se pudo rechazar la solicitud");
      }

      router.refresh();

    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      setBusy(false);
    }
  }

  if (!borradoSolicitado) {
    return (
      <div>
        <button
          type="button"
          onClick={() => setRequestOpen(true)}
          disabled={busy}
          className={`${btnDanger} ${btnSmall}`}
        >
          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
          Borrar definitivamente
        </button>

        {error && <p className="mt-1 text-xs text-danger">{error}</p>}

        <ConfirmDialog
          open={requestOpen}
          title="Solicitar borrado definitivo"
          description="¿Solicitar borrado definitivo de este catálogo? Un SUPER_ADMIN deberá aprobarlo."
          confirmLabel="Solicitar borrado"
          onConfirm={handleRequest}
          onCancel={() => setRequestOpen(false)}
        />
      </div>
    );
  }

  if (!appUser?.is_super_admin) {
    return (
      <Badge tone="warning" className="whitespace-normal">
        Borrado pendiente de aprobación{solicitadoPor ? ` (${solicitadoPor})` : ""}
      </Badge>
    );
  }

  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs text-warning">
        Borrado solicitado{solicitadoPor ? ` por ${solicitadoPor}` : ""}
      </p>

      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          onClick={openApprove}
          disabled={busy}
          className={`${btnDangerSolid} ${btnSmall}`}
        >
          Aprobar borrado
        </button>

        <button
          type="button"
          onClick={handleReject}
          disabled={busy}
          className={`${btnSecondary} ${btnSmall}`}
        >
          Rechazar (dejar en papelera)
        </button>
      </div>

      {error && <p className="text-xs text-danger">{error}</p>}

      <ConfirmDialog
        open={approveOpen}
        title="Aprobar borrado definitivo"
        description={
          <>
            Esta acción es <strong className="text-danger">IRREVERSIBLE</strong>.
            Se elimina el catálogo de la app. Escribe el nombre exacto del
            catálogo para confirmar: <strong className="text-ink">{catalogName}</strong>
          </>
        }
        confirmLabel="Borrar definitivamente"
        confirmDisabled={typedName !== catalogName}
        onConfirm={handleApprove}
        onCancel={() => setApproveOpen(false)}
      >
        <div className="space-y-4">
          <label className="flex items-start gap-2 text-sm text-ink">
            <input
              type="checkbox"
              checked={deleteFromBigQuery}
              onChange={(event) => setDeleteFromBigQuery(event.target.checked)}
              className="mt-0.5 h-4 w-4 rounded border-line accent-danger"
            />
            <span>
              También borrar la tabla física en BigQuery{" "}
              <span className="text-danger">
                (irreversible, se pierden los datos)
              </span>
              <span className="block text-xs text-muted">
                Si no lo marcas, solo se borra el catálogo de la app y la tabla
                física queda intacta.
              </span>
            </span>
          </label>

          <div>
            <label
              htmlFor={`confirm-name-${catalogId}`}
              className="mb-1.5 block text-sm font-medium text-ink"
            >
              Nombre del catálogo
            </label>

            <input
              id={`confirm-name-${catalogId}`}
              type="text"
              value={typedName}
              onChange={(event) => setTypedName(event.target.value)}
              data-autofocus
              autoComplete="off"
              placeholder={catalogName}
              className="w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink outline-none transition placeholder:text-muted/60 focus:border-danger focus:ring-2 focus:ring-danger/20"
            />
          </div>
        </div>
      </ConfirmDialog>
    </div>
  );
}
