"use client";

import { Trash2, X } from "lucide-react";
import { useState } from "react";

import Badge from "@/components/ui/Badge";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import LoadingButton from "@/components/ui/LoadingButton";
import { RowMenuItem, RowMenuNote, RowMenuSeparator } from "@/components/ui/RowActionsMenu";
import RowMenuFeedback, { RowMenuFeedbackMessages } from "@/components/ui/RowMenuFeedback";
import { btnSmall } from "@/components/ui/buttons";
import { useAuth } from "@/context/AuthContext";
import { parseApiError } from "@/lib/accessAdmin";
import { errorMessage } from "@/lib/asyncAction";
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
import { deletionKey, enqueueDeletion, releaseDeletion } from "@/lib/deletionQueue";
import { notifyDeletionRequestsChanged } from "@/lib/deletionRequestsBadge";
import { usePublishRowActionFeedback, useRowActionFeedback } from "@/lib/rowActionFeedback";
import { catalogLockKey, runWithRowLock, useRowLocked } from "@/lib/rowActionLock";
import { useGuardedAction, useRefreshPending } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";

interface DeletionRequestControlsProps {
  catalogId: string;
  catalogName: string;
  borradoSolicitado: boolean;
  solicitadoPor: string | null;
  // Dentro de un RowActionsMenu: las acciones son ítems del menú (mismos diálogos, textos, permisos y llamadas). La acción destructiva va al final.
  asMenuItem?: boolean;
  // La fila ya muestra «Eliminando…» en su etiqueta de estado: aqui solo se dibuja el error.
  progressInBadge?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Mensajes del proceso (mientras dura la solicitud real). No afirman nada que aun no haya terminado.
const LABEL_REQUESTING = "Solicitando borrado...";
const LABEL_REJECTING = "Rechazando...";

type Operation = "request" | "approve" | "reject";

async function failureOf(response: Response, fallback: string): Promise<Error> {
  const body = await response.json().catch(() => null);

  return new Error(parseApiError(response.status, body, fallback).message);
}

export default function DeletionRequestControls({
  catalogId,
  catalogName,
  borradoSolicitado,
  solicitadoPor,
  asMenuItem = false,
  progressInBadge = false,
}: DeletionRequestControlsProps) {
  const { appUser } = useAuth();

  // Una sola solicitud activa a la vez (los envios repetidos se ignoran) y el loader sigue hasta que la lista nueva llega del servidor (no se apaga entre la respuesta y la recarga).
  const { run, busy } = useGuardedAction();
  const { refresh, refreshing } = useRefreshPending();
  const [operation, setOperation] = useState<Operation | null>(null);
  const working = busy || refreshing;
  const active = working ? operation : null;

  const [error, setError] = useState<string | null>(null);

  const [requestOpen, setRequestOpen] = useState(false);
  const [approveOpen, setApproveOpen] = useState(false);
  const [deleteFromBigQuery, setDeleteFromBigQuery] = useState(false);
  const [typedName, setTypedName] = useState("");
  // Estado fisico de la tabla (ayuda previa: null = no se pudo saber) y confirmacion de A-28 cuando el backend responde que la tabla falta.
  const [tableExists, setTableExists] = useState<boolean | null>(null);
  const [missingTableOpen, setMissingTableOpen] = useState(false);

  // La mutacion respondio 2xx. Los dialogos NO se cierran antes: siguen abiertos con el loader hasta que la lista nueva llega del servidor (`finished`), y entonces se ocultan.
  const [completed, setCompleted] = useState(false);
  const finished = completed && !working;

  // Termina una mutacion exitosa: avisa al menu lateral (contador de pendientes) y recarga la lista.
  function succeeded() {
    setCompleted(true);
    notifyDeletionRequestsChanged();
    refresh();
  }

  // Turno SÍNCRONO por entidad antes de la petición: la tarjeta móvil y la tabla no pueden enviarla a la vez (ver lib/rowActionLock).
  // Solicitar, aprobar y rechazar (y desactivar/reactivar el catálogo) comparten el turno del CATÁLOGO: son incompatibles entre sí.
  async function handleRequest() {
    await runWithRowLock(catalogLockKey(catalogId), null, sendRequest);
  }

  async function sendRequest() {
    setOperation("request");
    setCompleted(false);
    setError(null);

    const outcome = await run(async () => {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/request-deletion`, { method: "POST" });

      if (!response.ok) {
        throw await failureOf(response, "No se pudo enviar la solicitud");
      }
    });

    if (outcome.status === "failed") {
      setError(errorMessage(outcome.error));      // el dialogo sigue abierto, sin loader y habilitado, con el motivo real
    } else if (outcome.status === "done") {
      succeeded();
    }
  }

  function openApprove() {
    setDeleteFromBigQuery(false);
    setTypedName("");
    setTableExists(null);
    setCompleted(false);
    setError(null);
    setApproveOpen(true);

    // Solo informativo: si falla, el dialogo funciona igual y el 409 de A-28 sigue protegiendo.
    authFetch(`${API_URL}/catalogs/${catalogId}/table-status`)
      .then(async (response) => (response.ok ? tableExistsFrom(await response.json()) : null))
      .then(setTableExists)
      .catch(() => setTableExists(null));
  }

  // Envia la aprobacion SIN dejar la ventana esperando: se cierra al confirmar y la fila muestra «Eliminando…» (ver lib/deletionQueue). Con la tabla fisica ausente y sin constancia,
  // el backend responde el 409 de A-28: se pide confirmacion y se reenvia con `acknowledge_missing_table`. Cualquier otro error se muestra en la fila.
  async function submitApproval(deletePhysicalTable: boolean, acknowledgeMissingTable: boolean) {
    await runWithRowLock(catalogLockKey(catalogId), null, () => sendApproval(deletePhysicalTable, acknowledgeMissingTable));
  }

  async function sendApproval(deletePhysicalTable: boolean, acknowledgeMissingTable: boolean) {
    setOperation("approve");
    setCompleted(false);
    setError(null);
    setApproveOpen(false);
    setMissingTableOpen(false);

    const approvalKey = deletionKey("catalog", catalogId);
    const outcome = await run(() => enqueueDeletion(approvalKey, async () => {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/approve-deletion`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildApprovalBody(deletePhysicalTable, acknowledgeMissingTable)),
      });

      if (response.ok) {
        return "deleted" as const;
      }

      const errorData = await response.json().catch(() => null);

      if (!acknowledgeMissingTable && isMissingTableConflict(response.status, errorData)) {
        return "missingTable" as const;
      }

      throw new Error(parseApiError(response.status, errorData, "No se pudo completar el borrado").message);
    }));

    if (outcome.status === "failed") {
      releaseDeletion(approvalKey, errorMessage(outcome.error));      // la fila vuelve a «Pendiente» con el motivo real
    } else if (outcome.status === "done") {
      if (outcome.value === "missingTable") {
        releaseDeletion(approvalKey);
        setMissingTableOpen(true);
      } else {
        succeeded();
      }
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
    await runWithRowLock(catalogLockKey(catalogId), LABEL_REJECTING, sendRejection);
  }

  async function sendRejection() {
    setOperation("reject");
    setError(null);

    const outcome = await run(async () => {
      const response = await authFetch(`${API_URL}/catalogs/${catalogId}/deletion-request`, { method: "DELETE" });

      if (!response.ok) {
        throw await failureOf(response, "No se pudo rechazar la solicitud");
      }
    });

    if (outcome.status === "failed") {
      setError(errorMessage(outcome.error));
    } else if (outcome.status === "done") {
      notifyDeletionRequestsChanged();
      refresh();
    }
  }

  const requesting = active === "request";
  const deleting = Boolean(useRowActionFeedback(deletionKey("catalog", catalogId)).pending);

  // Dentro de un menú, el progreso de «Rechazar» (no abre diálogo) y los errores que no muestra un diálogo abierto se dibujan FUERA del panel oculto (RowMenuFeedback). El estado se comparte por
  // entidad: la tarjeta móvil y la tabla no divergen y la variante hermana también bloquea la acción mientras hay una operación en curso.
  const feedbackKey = `deletion-request:${catalogId}`;
  const inlineError = borradoSolicitado
    ? error && !(approveOpen && !finished) && !(missingTableOpen && !finished) ? error : null
    : error && !(requestOpen && !finished) ? error : null;
  const shared = usePublishRowActionFeedback(feedbackKey, asMenuItem, active === "reject" ? LABEL_REJECTING : null, inlineError);
  const locked = useRowLocked(catalogLockKey(catalogId));
  const menuBusy = working || Boolean(shared.pending) || locked || deleting;

  if (!borradoSolicitado) {
    const openRequest = () => {
      setCompleted(false);
      setError(null);
      setRequestOpen(true);
    };

    return (
      <div role={asMenuItem ? "none" : undefined}>
        {asMenuItem ? (
          <RowMenuItem icon={Trash2} danger disabled={menuBusy} onSelect={openRequest}>
            Borrar definitivamente
          </RowMenuItem>
        ) : (
          <LoadingButton variant="danger" className={btnSmall} disabled={working} onClick={openRequest}>
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            Borrar definitivamente
          </LoadingButton>
        )}

        {asMenuItem && <RowMenuFeedback feedbackKey={feedbackKey} lock={{ key: catalogLockKey(catalogId), progress: LABEL_REJECTING }} />}

        {!asMenuItem && error && !(requestOpen && !finished) && <p role="alert" className="mt-1 text-xs text-danger">{error}</p>}

        <ConfirmDialog
          open={requestOpen && !finished}
          title="Solicitar borrado definitivo"
          description="¿Solicitar borrado definitivo de este catálogo? Un SUPER_ADMIN deberá aprobarlo."
          confirmLabel="Solicitar borrado"
          confirmIcon={<Trash2 className="h-4 w-4" aria-hidden="true" />}
          loading={requesting}
          loadingLabel={LABEL_REQUESTING}
          onConfirm={handleRequest}
          onCancel={() => setRequestOpen(false)}
        >
          {error && (
            <Alert tone="danger">
              {error}
            </Alert>
          )}
        </ConfirmDialog>
      </div>
    );
  }

  if (!appUser?.is_super_admin) {
    if (asMenuItem) {
      return <RowMenuNote>Borrado pendiente de aprobación{solicitadoPor ? ` (${solicitadoPor})` : ""}</RowMenuNote>;
    }

    return (
      <Badge tone="warning" className="whitespace-normal">
        Borrado pendiente de aprobación{solicitadoPor ? ` (${solicitadoPor})` : ""}
      </Badge>
    );
  }

  return (
    <div role={asMenuItem ? "none" : undefined} className={asMenuItem ? undefined : "flex flex-col gap-2"}>
      {asMenuItem ? (
        <>
          <RowMenuItem icon={X} disabled={menuBusy} onSelect={() => void handleReject()}>
            Rechazar (dejar en papelera)
          </RowMenuItem>

          <RowMenuSeparator />

          <RowMenuItem icon={Trash2} danger disabled={menuBusy} onSelect={openApprove}>
            Aprobar borrado
          </RowMenuItem>
        </>
      ) : (
        <>
          <p className="text-xs text-warning">
            Borrado solicitado{solicitadoPor ? ` por ${solicitadoPor}` : ""}
          </p>

          <div className="flex flex-wrap gap-2">
            <LoadingButton variant="dangerSolid" className={btnSmall} disabled={working || deleting} onClick={openApprove}>
              Aprobar borrado
            </LoadingButton>

            <LoadingButton
              variant="secondary"
              className={btnSmall}
              loading={active === "reject"}
              loadingLabel={LABEL_REJECTING}
              disabled={working || deleting}
              onClick={handleReject}
            >
              Rechazar (dejar en papelera)
            </LoadingButton>
          </div>
        </>
      )}

      {asMenuItem && <RowMenuFeedback feedbackKey={feedbackKey} lock={{ key: catalogLockKey(catalogId), progress: LABEL_REJECTING }} />}

      {asMenuItem && <RowMenuFeedback feedbackKey={deletionKey("catalog", catalogId)} errorsOnly={progressInBadge} />}

      {!asMenuItem && <ApprovalMessages feedbackKey={deletionKey("catalog", catalogId)} />}

      {!asMenuItem && error && !(approveOpen && !finished) && !(missingTableOpen && !finished) && <p role="alert" className="text-xs text-danger">{error}</p>}

      <ConfirmDialog
        open={approveOpen && !finished}
        title="Aprobar borrado definitivo"
        description={
          <>
            Esta acción es <strong className="text-danger">IRREVERSIBLE</strong>.
            Se elimina el catálogo de la app. Escribe el nombre exacto del
            catálogo para confirmar: <strong className="text-ink">{catalogName}</strong>
          </>
        }
        confirmLabel="Borrar definitivamente"
        confirmIcon={<Trash2 className="h-4 w-4" aria-hidden="true" />}
        confirmDisabled={typedName !== catalogName}
        onConfirm={handleApprove}
        onCancel={() => setApproveOpen(false)}
      >
        <div className="space-y-4">
          {tableExists === false ? (
            // La tabla no existe: no hay nada fisico que borrar, asi que no se ofrece la casilla; solo se elimina la metadata.
            <Alert tone="warning">
              <span>
                <strong>{TABLE_MISSING_WARNING_TITLE}</strong>{" "}
                {TABLE_MISSING_WARNING_BODY}
              </span>
            </Alert>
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
              className="min-h-10 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink outline-none transition placeholder:text-muted focus:border-danger focus:ring-2 focus:ring-danger/20 disabled:cursor-not-allowed disabled:opacity-60"
            />
          </div>

        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={missingTableOpen && !finished}
        title={MISSING_TABLE_TITLE}
        description={MISSING_TABLE_DESCRIPTION}
        confirmLabel={MISSING_TABLE_CONFIRM_LABEL}
        onConfirm={() => void submitApproval(true, true)}
        onCancel={() => setMissingTableOpen(false)}
      />
    </div>
  );
}

// Modo sin menu: progreso y error de la aprobacion junto a los botones.
function ApprovalMessages({ feedbackKey }: { feedbackKey: string }) {
  const feedback = useRowActionFeedback(feedbackKey);

  return <RowMenuFeedbackMessages pending={feedback.pending} error={feedback.error} />;
}
