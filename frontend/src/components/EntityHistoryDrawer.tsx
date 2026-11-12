"use client";

import { CalendarClock, History, Pencil, RotateCcw, UserMinus } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import EntityActionDialog, { type ActionField, type EntityActionKind } from "@/components/EntityActionDialog";
import Badge from "@/components/ui/Badge";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import Modal from "@/components/ui/Modal";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import {
  VERSION_STATUS_LABELS,
  VERSION_STATUS_TONES,
  canChangeEntity,
  canCloseEntity,
  canReactivateEntity,
  entityState,
  sortedVersions,
  versionStatus,
  vigenciaText,
  type EntityHistory,
  type HistoryVersion,
} from "@/lib/catalogVigencia";
import { fetchHistory } from "@/lib/temporalApi";
import { type TemporalFailure } from "@/lib/temporalErrors";
import { displayValue } from "@/lib/temporalValues";

export interface DrawerField extends ActionField {
  etiqueta: string;
  clave_negocio?: boolean | null;
  versionado?: boolean | null;
}

interface EntityHistoryDrawerProps {
  open: boolean;
  organizationId: string;
  catalogId: string;
  entityId: string;
  entityLabel: string;
  // Campos de negocio (normales, activos) en orden, con sus banderas de vigencia.
  fields: DrawerField[];
  // Permisos del rol efectivo (el backend vuelve a autorizar): escribir registros y corregir versiones cerradas.
  canWrite: boolean;
  canCorrectClosed: boolean;
  // Accion que se abre en cuanto carga el historial (atajos de la fila).
  initialAction?: EntityActionKind | null;
  onClose: () => void;
  // Se aplico una operacion: la lista se refresca.
  onChanged: () => void;
}

// «Ver historial»: linea de tiempo de la entidad (mas reciente primero) con estado en TEXTO (Vigente / Programada / Cerrada), fechas en lenguaje de negocio y las acciones de historial.
export default function EntityHistoryDrawer({
  open,
  organizationId,
  catalogId,
  entityId,
  entityLabel,
  fields,
  canWrite,
  canCorrectClosed,
  initialAction = null,
  onClose,
  onChanged,
}: EntityHistoryDrawerProps) {
  const [history, setHistory] = useState<EntityHistory | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "success" | "warning"; text: string } | null>(null);
  const [action, setAction] = useState<EntityActionKind | null>(null);
  const pendingAction = useRef<EntityActionKind | null>(initialAction);

  const apply = useCallback((result: Awaited<ReturnType<typeof fetchHistory>>) => {
    setLoading(false);

    if (!result.ok) {
      setError(result.failure.message);

      return null;
    }

    setHistory(result.data);

    return result.data;
  }, []);

  // Recarga explicita (tras una operacion o un conflicto): vuelve a pedir la entidad al backend.
  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    apply(await fetchHistory(catalogId, entityId));
  }, [apply, catalogId, entityId]);

  // Carga inicial al abrir (el panel nace con `loading = true`).
  useEffect(() => {
    if (!open) {
      return;
    }

    let cancelled = false;

    void fetchHistory(catalogId, entityId).then((result) => {
      if (cancelled) {
        return;
      }

      const data = apply(result);

      // Atajo de la fila: abre la accion pedida una vez que se conoce la version real de la entidad.
      if (data && pendingAction.current) {
        setAction(pendingAction.current);
      }

      pendingAction.current = null;
    });

    return () => {
      cancelled = true;
    };
  }, [open, catalogId, entityId, apply]);

  const versions = history ? sortedVersions(history.versiones) : [];
  const state = history ? entityState(history.versiones) : null;
  const versionedFields = fields.filter((field) => field.versionado === true);

  function handleDone(message: string) {
    setAction(null);
    setNotice({ tone: "success", text: message });
    void reload();
    onChanged();
  }

  // Version obsoleta (u otra entidad cambio): no se sobrescribe nada; se recarga el historial y se pide revisar.
  function handleReload(failure: TemporalFailure) {
    setAction(null);
    setNotice({ tone: "warning", text: failure.message });
    void reload();
    onChanged();
  }

  return (
    <>
      <Modal open={open} title={`Historial · ${entityLabel}`} description="Versiones del registro, de la más reciente a la más antigua." onClose={onClose} size="lg">
        <LoadingOverlay active={loading} label="Cargando historial…">
          <div className="min-h-[8rem] space-y-4" data-entity-history>
            {notice && (
              <p
                role={notice.tone === "warning" ? "alert" : "status"}
                data-history-notice={notice.tone}
                className={`rounded-lg border p-3 text-sm ${notice.tone === "warning" ? "border-warning-border bg-warning-soft text-warning" : "border-success-border bg-success-soft text-success"}`}
              >
                {notice.text}
              </p>
            )}

            {error && (
              <p role="alert" className="rounded-lg border border-danger/30 bg-danger-soft p-3 text-sm text-danger">
                {error}
              </p>
            )}

            {history && !history.consistente && (
              <p role="alert" className="rounded-lg border border-warning-border bg-warning-soft p-3 text-sm text-warning">
                El historial de este registro tiene inconsistencias. No hagas cambios y avisa a un administrador.
              </p>
            )}

            {history && state && canWrite && (canChangeEntity(state) || canCloseEntity(state) || canReactivateEntity(state)) && (
              <div className="flex flex-wrap gap-2" data-history-actions>
                {canChangeEntity(state) && (
                  <button type="button" onClick={() => setAction("version")} className={`${btnSecondary} ${btnSmall}`}>
                    <CalendarClock className="h-4 w-4" aria-hidden="true" />
                    Nueva vigencia
                  </button>
                )}

                {canCloseEntity(state) && (
                  <button type="button" onClick={() => setAction("close")} className={`${btnSecondary} ${btnSmall}`}>
                    <UserMinus className="h-4 w-4" aria-hidden="true" />
                    Dar de baja
                  </button>
                )}

                {canReactivateEntity(state) && (
                  <button type="button" onClick={() => setAction("reactivate")} className={`${btnSecondary} ${btnSmall}`}>
                    <RotateCcw className="h-4 w-4" aria-hidden="true" />
                    Reingresar
                  </button>
                )}
              </div>
            )}

            {versions.length > 0 && (
              <ol className="space-y-3 border-l-2 border-line pl-4" aria-label="Versiones del registro">
                {versions.map((version) => (
                  <VersionItem
                    key={version.registro_id ?? version.version}
                    version={version}
                    fields={fields}
                    organizationId={organizationId}
                    catalogId={catalogId}
                    canWrite={canWrite}
                    canCorrectClosed={canCorrectClosed}
                  />
                ))}
              </ol>
            )}

            {!loading && !error && history && versions.length === 0 && (
              <p className="flex items-center gap-2 text-sm text-muted">
                <History className="h-4 w-4" aria-hidden="true" />
                Este registro no tiene versiones.
              </p>
            )}
          </div>
        </LoadingOverlay>
      </Modal>

      {action && state && state.expectedVersion !== null && state.last && (
        <EntityActionDialog
          open
          kind={action}
          catalogId={catalogId}
          entityId={entityId}
          entityLabel={entityLabel}
          expectedVersion={state.expectedVersion}
          versionedFields={versionedFields}
          currentValues={state.last.valores}
          onClose={() => setAction(null)}
          onDone={handleDone}
          onReload={handleReload}
        />
      )}
    </>
  );
}

function VersionItem({
  version,
  fields,
  organizationId,
  catalogId,
  canWrite,
  canCorrectClosed,
}: {
  version: HistoryVersion;
  fields: DrawerField[];
  organizationId: string;
  catalogId: string;
  canWrite: boolean;
  canCorrectClosed: boolean;
}) {
  const status = versionStatus(version);
  const dates = vigenciaText(version);
  // Corregir una version CERRADA exige permiso de administracion; una vigente o programada, el de escritura. Sin permiso: solo lectura.
  const canCorrect = Boolean(version.registro_id) && canWrite && (status !== "cerrada" || canCorrectClosed);

  return (
    <li className="relative rounded-lg border border-line bg-surface p-3" data-version={version.version} data-status={status}>
      <span className="absolute -left-[1.4rem] top-4 h-2.5 w-2.5 rounded-full border-2 border-surface bg-primary" aria-hidden="true" />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-ink">Versión {version.version}</h3>
          <Badge tone={VERSION_STATUS_TONES[status]}>{VERSION_STATUS_LABELS[status]}</Badge>
        </div>

        {canCorrect ? (
          <Link
            href={`/organizations/${organizationId}/catalogs/${catalogId}/records/${version.registro_id}/edit`}
            className={`${btnSecondary} ${btnSmall}`}
            aria-label={`Corregir versión ${version.version}`}
          >
            <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
            Corregir versión
          </Link>
        ) : (
          status === "cerrada" && <span className="text-xs text-muted">Solo lectura</span>
        )}
      </div>

      <p className="mt-1 text-sm text-secondary">
        Vigente desde {dates.desde}
        {dates.baja ? ` · Fecha de baja: ${dates.baja}` : " · Sin fecha de baja"}
      </p>

      <dl className="mt-2 grid gap-x-4 gap-y-1 text-sm sm:grid-cols-2">
        {fields.map((field) => (
          <div key={field.nombre_campo} className="min-w-0">
            <dt className="text-xs text-muted">
              {field.etiqueta || field.nombre_campo}
              {field.versionado === true && <span className="ml-1">(genera vigencia)</span>}
            </dt>
            <dd className="break-words text-ink">{displayValue(version.valores[field.nombre_campo])}</dd>
          </div>
        ))}
      </dl>
    </li>
  );
}
