"use client";

import { AlertTriangle, Trash2 } from "lucide-react";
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
import { parseApiError } from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";
import {
  MISSING_TABLE_CONFIRM_LABEL,
  MISSING_TABLE_DESCRIPTION,
  MISSING_TABLE_TITLE,
  TABLE_MISSING_WARNING_BODY,
  TABLE_MISSING_WARNING_TITLE,
  buildApprovalBody,
  isMissingTableConflict,
  tableExistsFrom,
} from "@/lib/deletionApproval";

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
  // Estado fisico de la tabla (ayuda previa: null = no se pudo saber) y confirmacion de A-28 cuando el backend responde que la tabla falta.
  const [tableExists, setTableExists] = useState<boolean | null>(null);
  const [missingTableOpen, setMissingTableOpen] = useState(false);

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
    setTableExists(null);
    setApproveOpen(true);

    // Solo informativo: si falla, el dialogo funciona igual y el 409 de A-28 sigue protegiendo.
    authFetch(`${API_URL}/catalogs/${catalogId}/table-status`)
      .then(async (response) => (response.ok ? tableExistsFrom(await response.json()) : null))
      .then(setTableExists)
      .catch(() => setTableExists(null));
  }

  // Envia la aprobacion. Con la tabla fisica ausente y sin constancia, el backend responde el 409 de A-28: se pide confirmacion y se reenvia con
  // `acknowledge_missing_table`. Cualquier otro error se muestra tal cual.
  async function submitApproval(deletePhysicalTable: boolean, acknowledgeMissingTable: boolean) {
    setApproveOpen(false);
    setMissingTableOpen(false);
    setBusy(true);
    setError(null);

    try {
      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/approve-deletion`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(buildApprovalBody(deletePhysicalTable, acknowledgeMissingTable)),
        }
      );

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);

        if (!acknowledgeMissingTable && isMissingTableConflict(response.status, errorData)) {
          setMissingTableOpen(true);

          return;
        }

        throw new Error(parseApiError(response.status, errorData, "No se pudo completar el borrado").message);
      }

      router.refresh();

    } catch (err) {
      setError(err instanceof Error ? err.message : "Ocurrió un error inesperado");
    } finally {
      setBusy(false);
    }
  }

  // Solo se ejecuta si el nombre escrito coincide exactamente (el botón del
  // diálogo permanece deshabilitado mientras no coincida). Si se sabe que la tabla no existe, no se pide borrarla.
  function handleApprove() {
    if (typedName !== catalogName) {
      return;
    }

    void submitApproval(tableExists === false ? false : deleteFromBigQuery, false);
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
          {tableExists === false ? (
            // La tabla no existe: no hay nada fisico que borrar, asi que no se ofrece la casilla; solo se elimina la metadata.
            <div role="status" className="flex items-start gap-2 rounded-md border border-warning-border bg-warning-soft px-3 py-2 text-sm text-warning">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              <span>
                <strong>{TABLE_MISSING_WARNING_TITLE}</strong>{" "}
                {TABLE_MISSING_WARNING_BODY}
              </span>
            </div>
          ) : (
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
          )}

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
              className="min-h-10 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink outline-none transition placeholder:text-muted focus:border-danger focus:ring-2 focus:ring-danger/20"
            />
          </div>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={missingTableOpen}
        title={MISSING_TABLE_TITLE}
        description={MISSING_TABLE_DESCRIPTION}
        confirmLabel={MISSING_TABLE_CONFIRM_LABEL}
        onConfirm={() => void submitApproval(true, true)}
        onCancel={() => setMissingTableOpen(false)}
      />
    </div>
  );
}
