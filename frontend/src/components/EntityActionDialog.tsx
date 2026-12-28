"use client";

import { Archive, Plus, RotateCcw, X } from "lucide-react";
import { useMemo, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import ButtonGroup from "@/components/ui/ButtonGroup";
import { modalFooterClass } from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import Modal from "@/components/ui/Modal";
import { btnSecondary } from "@/components/ui/buttons";
import {
  MSG_FUTURE_NOTE,
  MSG_RETROACTIVE_WARNING,
  buildChangePayload,
  buildClosePayload,
  buildReactivatePayload,
  effectiveDateError,
  effectiveKind,
  formatBusinessDate,
  todayHermosillo,
} from "@/lib/catalogVigencia";
import { postClose, postNewVersion, postReactivate } from "@/lib/temporalApi";
import { needsReload, type TemporalFailure } from "@/lib/temporalErrors";
import { MSG_TIMESTAMP_HINT, stepOf } from "@/lib/recordIntegrity";
import { displayValue, editedValues, parseAll, parseFieldText, textOf, type ValueField } from "@/lib/temporalValues";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import Alert from "@/components/ui/Alert";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

export type EntityActionKind = "version" | "close" | "reactivate";

export interface ActionField extends ValueField {
  nombre_campo: string;
}

interface EntityActionDialogProps {
  open: boolean;
  kind: EntityActionKind;
  catalogId: string;
  entityId: string;
  entityLabel: string;
  // Version REAL recibida del backend (ultima version de la entidad): nunca un conteo visual.
  expectedVersion: number;
  // Campos que generan nueva vigencia (editables en «Nueva vigencia» y opcionales en «Reingresar»).
  versionedFields: ActionField[];
  // Valores de la ultima version (base del formulario y del resumen).
  currentValues: Record<string, unknown>;
  onClose: () => void;
  // Operacion aplicada: el padre recarga la entidad y la lista.
  onDone: (message: string) => void;
  // Version obsoleta / entidad ya no existe: el padre recarga el historial y avisa. No se sobrescribe nada.
  onReload: (failure: TemporalFailure) => void;
}

const TEXT: Record<EntityActionKind, { title: string; date: string; dateHint: string; submit: string; loading: string; success: string }> = {
  version: {
    title: "Nueva vigencia",
    date: "Fecha efectiva",
    dateHint: "Primer día en que los nuevos valores están vigentes.",
    submit: "Crear nueva vigencia",
    loading: "Actualizando vigencia…",
    success: "Nueva vigencia registrada.",
  },
  close: {
    title: "Dar de baja",
    date: "Fecha de baja (último día vigente)",
    dateHint: "Es el último día en que el registro sigue vigente.",
    submit: "Dar de baja",
    loading: "Registrando baja…",
    success: "Baja registrada.",
  },
  reactivate: {
    title: "Reingresar",
    date: "Fecha de reingreso",
    dateHint: "Primer día en que el registro vuelve a estar vigente. Es el mismo registro, no uno nuevo.",
    submit: "Reingresar",
    loading: "Registrando reingreso…",
    success: "Reingreso registrado.",
  },
};

// Dialogo de las operaciones de historial sobre UNA entidad: nueva vigencia (cambiar asignacion), baja y reingreso. Pide siempre la fecha de forma explicita (sin «hoy» silencioso), muestra el efecto
// antes de confirmar y mantiene el loader mientras el backend procesa (5-17 s). El boton y el cierre quedan bloqueados mientras la operacion esta activa (sin doble envio).
export default function EntityActionDialog({
  open,
  kind,
  catalogId,
  entityId,
  entityLabel,
  expectedVersion,
  versionedFields,
  currentValues,
  onClose,
  onDone,
  onReload,
}: EntityActionDialogProps) {
  const text = TEXT[kind];
  const editsValues = kind === "version" || kind === "reactivate";

  const [date, setDate] = useState("");
  const [initialTexts] = useState<Record<string, string>>(() =>
    Object.fromEntries(versionedFields.map((field) => [field.nombre_campo, textOf(field.tipo, currentValues[field.nombre_campo])])),
  );
  const [texts, setTexts] = useState(initialTexts);
  const [submitting, setSubmitting] = useState(false);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);
  const unsaved = useUnsavedChanges({ dirty: date !== "" || versionedFields.some((field) => texts[field.nombre_campo] !== initialTexts[field.nombre_campo]), busy: submitting });

  const today = todayHermosillo();
  const dateProblem = effectiveDateError(date);
  const kindOfDate = effectiveKind(date, today);

  // Resumen del efecto: solo lo que cambia.
  const parsed = useMemo(() => (editsValues ? parseAll(versionedFields, texts) : null), [editsValues, versionedFields, texts]);
  const changes = parsed && parsed.ok ? editedValues(versionedFields, currentValues, texts, parsed.values) : {};
  const changeCount = Object.keys(changes).length;
  const valuesProblem = parsed && !parsed.ok ? parsed.message : null;
  const noChangesProblem = kind === "version" && parsed?.ok && changeCount === 0 ? "Modifica al menos un campo para crear una nueva vigencia." : null;

  const blockingProblem = dateProblem ?? valuesProblem ?? noChangesProblem;

  const fieldProblem = (field: ActionField): string | null => {
    const value = parseFieldText(field, texts[field.nombre_campo] ?? "");

    return value.ok ? null : value.message;
  };

  async function handleSubmit() {
    if (submitting) {
      return;
    }

    setTouched(true);

    if (blockingProblem) {
      const invalid = dateProblem ? undefined : (versionedFields.find((field) => fieldProblem(field) !== null) ?? versionedFields[0]);

      document.getElementById(invalid ? `entity-action-${invalid.nombre_campo}` : "entity-action-date")?.focus();

      return;
    }

    if (!submitGuard.tryStart()) {
      return;
    }

    setSubmitting(true);
    setError(null);

    const result =
      kind === "version"
        ? await postNewVersion(catalogId, entityId, buildChangePayload({ values: changes, effectiveDate: date, expectedVersion }))
        : kind === "close"
          ? await postClose(catalogId, entityId, buildClosePayload({ closeDate: date, expectedVersion }))
          : await postReactivate(catalogId, entityId, buildReactivatePayload({ startDate: date, expectedVersion, values: changes }));

    // Aplicada, o con el registro cambiado por otra persona: el dialogo sigue bloqueado hasta cerrarse.
    if (result.ok) {
      unsaved.leave(() => onDone(text.success));

      return;
    }

    if (needsReload(result.failure)) {
      // Nada se sobrescribe: se cierra el dialogo y el padre recarga la entidad para que el usuario revise y reintente.
      unsaved.leave(() => onReload(result.failure));

      return;
    }

    submitGuard.finish();
    setSubmitting(false);

    setError(result.failure.message);
  }

  const shownError = error ?? (touched ? blockingProblem : null);

  return (
    <Modal
      open={open}
      title={`${text.title} · ${entityLabel}`}
      description={kind === "close" ? "No elimina el historial: el registro deja de aparecer como vigente después de esa fecha." : undefined}
      // Mientras la operacion esta activa el dialogo no se cierra (Escape, fondo o Cancelar).
      busy={submitting}
      onClose={() => unsaved.request(onClose)}
      size="lg"
    >
      <LoadingOverlay active={submitting} label={text.loading} description="Puede tardar unos segundos. No cierres esta ventana.">
        <form
          className="space-y-5"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void handleSubmit();
          }}
        >
          <FormField label={text.date} htmlFor="entity-action-date" required hint={text.dateHint} error={touched ? dateProblem : null}>
            <input
              id="entity-action-date"
              data-autofocus
              type="date"
              value={date}
              onChange={(event) => {
                setDate(event.target.value);
                setError(null);
              }}
              disabled={submitting}
              required
              aria-invalid={touched && dateProblem !== null}
              className={inputClass}
            />
          </FormField>

          {date && kindOfDate === "pasada" && kind !== "close" && (
            <Alert tone="warning" role="note" data-retroactive-warning>
              {MSG_RETROACTIVE_WARNING}
            </Alert>
          )}

          {date && kindOfDate === "futura" && kind !== "close" && (
            <p role="note" data-future-note className="rounded-lg border border-info-border bg-info-soft p-3 text-sm text-info">
              {MSG_FUTURE_NOTE}
            </p>
          )}

          {editsValues && versionedFields.length > 0 && (
            <fieldset className="space-y-4" disabled={submitting}>
              <legend className="mb-1 text-sm font-semibold text-ink">{kind === "version" ? "Campos que generan nueva vigencia" : "Valores al reingresar (opcional)"}</legend>

              <div className="grid gap-4 md:grid-cols-2">
                {versionedFields.map((field) => (
                  <FormField
                    key={field.nombre_campo}
                    label={field.etiqueta || field.nombre_campo}
                    htmlFor={`entity-action-${field.nombre_campo}`}
                    required={field.obligatorio}
                    hint={field.tipo.toUpperCase() === "TIMESTAMP" ? MSG_TIMESTAMP_HINT : undefined}
                    error={touched ? fieldProblem(field) : null}
                  >
                    {field.tipo.toUpperCase() === "BOOL" ? (
                      <select
                        id={`entity-action-${field.nombre_campo}`}
                        value={texts[field.nombre_campo] ?? ""}
                        onChange={(event) => setTexts((current) => ({ ...current, [field.nombre_campo]: event.target.value }))}
                        className={inputClass}
                      >
                        <option value="">Seleccionar</option>
                        <option value="true">Sí</option>
                        <option value="false">No</option>
                      </select>
                    ) : (
                      <input
                        id={`entity-action-${field.nombre_campo}`}
                        type={inputTypeOf(field.tipo)}
                        step={stepOf(field.tipo)}
                        value={texts[field.nombre_campo] ?? ""}
                        onChange={(event) => setTexts((current) => ({ ...current, [field.nombre_campo]: event.target.value }))}
                        className={inputClass}
                      />
                    )}
                  </FormField>
                ))}
              </div>
            </fieldset>
          )}

          {kind === "version" && versionedFields.length === 0 && (
            <p role="note" className="text-sm text-muted">
              Este catálogo no tiene campos que generen una nueva vigencia.
            </p>
          )}

          {/* Resumen del efecto antes de confirmar. */}
          <div data-effect-summary className="rounded-lg border border-line bg-hover p-3 text-sm text-ink" aria-live="polite">
            <p className="font-semibold">Efecto</p>

            {kind === "close" && (
              <p className="mt-1">
                {date && !dateProblem
                  ? `${entityLabel} seguirá vigente hasta el ${formatBusinessDate(date)} y dejará de aparecer como vigente después. El historial se conserva.`
                  : "Indica la fecha de baja para ver el efecto."}
              </p>
            )}

            {kind === "reactivate" && (
              <p className="mt-1">
                {date && !dateProblem
                  ? `${entityLabel} volverá a estar vigente desde el ${formatBusinessDate(date)}, con el mismo registro (no se crea uno nuevo).`
                  : "Indica la fecha de reingreso para ver el efecto."}
              </p>
            )}

            {kind === "version" && (
              <>
                <p className="mt-1">
                  {date && !dateProblem ? `Desde el ${formatBusinessDate(date)}:` : "Indica la fecha efectiva para ver el efecto."}
                </p>

                {changeCount > 0 && (
                  <ul className="mt-1 list-disc space-y-0.5 pl-5">
                    {Object.entries(changes).map(([name, value]) => {
                      const field = versionedFields.find((item) => item.nombre_campo === name);

                      return (
                        <li key={name}>
                          {field?.etiqueta || name}: {summaryText(field, currentValues[name], texts[name], value)}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </>
            )}
          </div>

          {shownError && (
            <Alert tone="danger" data-action-error>
              {shownError}
            </Alert>
          )}

          <div className={modalFooterClass}>
            <ButtonGroup>
              <button type="button" onClick={() => unsaved.request(onClose)} disabled={submitting} className={btnSecondary}>
                <X className="h-4 w-4" aria-hidden="true" />
                Cancelar
              </button>

              <LoadingButton
                type="submit"
                icon={kind === "close" ? <Archive className="h-4 w-4" aria-hidden="true" /> : kind === "version" ? <Plus className="h-4 w-4" aria-hidden="true" /> : <RotateCcw className="h-4 w-4" aria-hidden="true" />}
                variant={kind === "close" ? "dangerSolid" : "primary"} loading={submitting} loadingLabel={text.loading} disabled={touched && blockingProblem !== null}>
                {text.submit}
              </LoadingButton>
            </ButtonGroup>
          </div>
        </form>
      </LoadingOverlay>

      <UnsavedChangesDialog {...unsaved.dialog} />
    </Modal>
  );
}

// Antes → despues. Fechas y horas se muestran como se capturan (hora de Hermosillo para TIMESTAMP), no como viajan.
function summaryText(field: ActionField | undefined, current: unknown, text: string | undefined, value: unknown): string {
  const type = field?.tipo.toUpperCase() ?? "";

  if (type !== "DATETIME" && type !== "TIMESTAMP") {
    return `${displayValue(current)} → ${displayValue(value)}`;
  }

  return `${displayValue(textOf(type, current)).replace("T", " ")} → ${displayValue(text).replace("T", " ")}`;
}

function inputTypeOf(type: string): string {
  switch (type.toUpperCase()) {
    case "INT64":
    case "NUMERIC":
      return "number";
    case "DATE":
      return "date";
    case "DATETIME":
    case "TIMESTAMP":
      return "datetime-local";
    default:
      return "text";
  }
}
