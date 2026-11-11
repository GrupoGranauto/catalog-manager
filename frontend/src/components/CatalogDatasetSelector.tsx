import { CircleAlert, Lock } from "lucide-react";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import { btnSecondary } from "@/components/ui/buttons";
import {
  MSG_DATASET_ASSIGNED,
  MSG_DATASET_CHOOSE,
  MSG_DATASET_LOADING,
  MSG_DATASET_NOT_AVAILABLE_HINT,
  isFixedDataset,
  type DatasetState,
} from "@/lib/catalogDataset";

interface CatalogDatasetSelectorProps {
  state: DatasetState;
  onChange: (dataset: string) => void;
  onRetry: () => void;
  disabled?: boolean;
  // Rechazo del servidor sobre el dataset elegido (no permitido / ya no disponible): se muestra debajo del selector.
  error?: string | null;
}

// Destino del catalogo: PROYECTO de solo lectura (viene de la respuesta del backend, nunca de un valor fijo) y DATASET elegido SOLO entre las opciones cargadas. No hay entrada libre.
// Un dataset: fijo y deshabilitado. Varios: selector (el default que indica el backend; si no llega ninguno, sin seleccion). El dataset es inmutable despues de crear el catalogo.
export default function CatalogDatasetSelector({ state, onChange, onRetry, disabled = false, error = null }: CatalogDatasetSelectorProps) {
  const fixed = isFixedDataset(state);
  const message = state.message;

  return (
    <SectionCard title="Destino" description="El proyecto lo define la organización. El dataset se elige al crear el catálogo y no se puede cambiar después.">
      <div data-dataset-section data-dataset-status={state.status} className="grid gap-5">
        {state.status === "loading" && <AutoInsightsLoader size="sm" label={MSG_DATASET_LOADING} />}

        {(state.status === "error" || state.status === "forbidden") && (
          <div data-dataset-error role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-danger/30 bg-danger-soft p-3 text-sm text-danger">
            <CircleAlert className="h-4 w-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />
            <span className="min-w-0 flex-1">{message}</span>

            {state.status === "error" && (
              <button type="button" onClick={onRetry} disabled={disabled} className={btnSecondary}>
                Reintentar
              </button>
            )}
          </div>
        )}

        {state.status === "empty" && (
          <div data-dataset-empty role="alert" className="rounded-lg border border-line-strong bg-hover p-3 text-sm text-ink">
            <p className="font-medium">{message}</p>
            <p className="mt-1 text-muted">{MSG_DATASET_NOT_AVAILABLE_HINT}</p>
          </div>
        )}

        {state.status === "ready" && (
          <>
            <FormField label="Proyecto" htmlFor="dataset_project">
              {/* Solo lectura y sin `name`: no forma parte del formulario ni del payload. */}
              <input id="dataset_project" type="text" readOnly value={state.project} className={`${inputClass} bg-hover text-secondary`} />
            </FormField>

            <FormField
              label="Dataset"
              htmlFor="dataset_bigquery"
              required
              hint={fixed ? MSG_DATASET_ASSIGNED : state.selected === null ? MSG_DATASET_CHOOSE : undefined}
            >
              <div className="relative">
                <select
                  id="dataset_bigquery"
                  required
                  value={state.selected ?? ""}
                  disabled={disabled || fixed}
                  onChange={(event) => onChange(event.target.value)}
                  aria-invalid={error ? true : undefined}
                  aria-describedby={error ? "dataset_bigquery_error" : undefined}
                  className={inputClass}
                >
                  {state.selected === null && (
                    <option value="" disabled>
                      Selecciona un dataset
                    </option>
                  )}

                  {state.options.map((option) => (
                    <option key={option.dataset} value={option.dataset}>
                      {option.dataset}
                    </option>
                  ))}
                </select>

                {fixed && <Lock className="pointer-events-none absolute right-8 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted" strokeWidth={1.75} aria-hidden="true" />}
              </div>

              {error && (
                <p id="dataset_bigquery_error" data-dataset-rejection role="alert" className="mt-2 flex items-start gap-1.5 text-xs text-danger">
                  <CircleAlert className="mt-px h-3.5 w-3.5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
                  {error}
                </p>
              )}
            </FormField>
          </>
        )}
      </div>
    </SectionCard>
  );
}
