"use client";

import { useEffect, useState, type FormEvent } from "react";

import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import Modal from "@/components/ui/Modal";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import { requestLeave } from "@/lib/unsavedChanges";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import { AccessApiError, createJobTitle, getJobTitles, updateJobTitle, type JobTitles } from "@/services/access";

type Title = JobTitles["data"][number];

const describeError = (error: unknown) => (error instanceof AccessApiError ? error.message : "Ocurrió un error inesperado.");

// Catalogo global de puestos: alta, cambio de nombre y baja logica (un puesto dado de baja deja de ofrecerse; quien lo tiene lo conserva).
function JobTitlesList({ onBusy }: { onBusy: (busy: boolean) => void }) {
  const [titles, setTitles] = useState<JobTitles | null>(null);
  const [nombre, setNombre] = useState("");
  const [editing, setEditing] = useState<Title | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const submitGuard = useSubmitGuard();
  const unsaved = useUnsavedChanges({ dirty: nombre.trim() !== (editing?.nombre ?? ""), busy: busy !== null });

  useEffect(() => {
    let active = true;

    getJobTitles().then(
      (result) => active && setTitles(result),
      (err) => active && setError(describeError(err))
    );

    return () => {
      active = false;
    };
  }, []);

  async function run(name: string, action: () => Promise<JobTitles>) {
    if (!submitGuard.tryStart()) {
      return;
    }

    setBusy(name);
    onBusy(true);
    setError(null);

    try {
      setTitles(await action());
      setNombre("");
      setEditing(null);
    } catch (err) {
      setError(describeError(err));
    } finally {
      submitGuard.finish();
      setBusy(null);
      onBusy(false);
    }
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const text = nombre.trim();

    if (text) {
      void run("save", () => (editing ? updateJobTitle(editing.puesto_id, text, editing.activo) : createJobTitle(text)));
    }
  }

  if (!titles) {
    return error ? <Alert tone="danger">{error}</Alert> : <p className="text-sm text-muted">Cargando puestos...</p>;
  }

  if (!titles.available) {
    return <Alert tone="warning">El catálogo de puestos todavía no está disponible.</Alert>;
  }

  return (
    <div className="space-y-4">
      <form onSubmit={handleSubmit} className="flex flex-wrap items-end gap-2">
        <FormField label={editing ? "Cambiar nombre" : "Nuevo puesto"} htmlFor="job_title_name" className="min-w-0 flex-1">
          <input id="job_title_name" data-autofocus maxLength={80} disabled={busy !== null} value={nombre} onChange={(event) => setNombre(event.target.value)} className={inputClass} />
        </FormField>

        <LoadingButton type="submit" loading={busy === "save"} loadingLabel="Guardando..." disabled={busy !== null || !nombre.trim()}>
          {editing ? "Guardar" : "Agregar"}
        </LoadingButton>

        {editing && (
          <button
            type="button"
            disabled={busy !== null}
            className={btnSecondary}
            onClick={() => {
              setEditing(null);
              setNombre("");
            }}
          >
            Cancelar
          </button>
        )}
      </form>

      {error && <Alert tone="danger">{error}</Alert>}

      {titles.data.length === 0 ? (
        <p className="text-sm text-muted">Todavía no hay puestos.</p>
      ) : (
        <ul className="max-h-[45vh] divide-y divide-line overflow-y-auto rounded-lg border border-line">
          {titles.data.map((title) => (
            <li key={title.puesto_id} className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm">
              <span className="min-w-0 flex-1 break-words text-ink">{title.nombre}</span>
              {!title.activo && <Badge tone="neutral">Inactivo</Badge>}

              <button
                type="button"
                disabled={busy !== null}
                className={`${btnSecondary} ${btnSmall}`}
                onClick={() => {
                  setEditing(title);
                  setNombre(title.nombre);
                }}
              >
                Renombrar
              </button>

              <LoadingButton
                variant="secondary"
                className={btnSmall}
                loading={busy === title.puesto_id}
                loadingLabel="Guardando..."
                disabled={busy !== null}
                onClick={() => void run(title.puesto_id, () => updateJobTitle(title.puesto_id, title.nombre, !title.activo))}
              >
                {title.activo ? "Dar de baja" : "Reactivar"}
              </LoadingButton>
            </li>
          ))}
        </ul>
      )}

      <UnsavedChangesDialog {...unsaved.dialog} />
    </div>
  );
}

export default function JobTitlesDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [busy, setBusy] = useState(false);

  return (
    <Modal open={open} size="lg" busy={busy} title="Puestos" description="Catálogo común a todas las organizaciones. Un puesto no concede permisos." onClose={() => requestLeave(onClose)}>
      <JobTitlesList onBusy={setBusy} />
    </Modal>
  );
}
