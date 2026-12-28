"use client";

import { Check, X } from "lucide-react";
import { useMemo, useRef, useState, type FormEvent } from "react";

import CatalogPicker from "@/components/access/CatalogPicker";
import FormField, { inputClass } from "@/components/ui/FormField";
import Modal from "@/components/ui/Modal";
import MultiSelect from "@/components/ui/MultiSelect";
import { btnSecondary } from "@/components/ui/buttons";
import ButtonGroup from "@/components/ui/ButtonGroup";
import { modalFooterClass } from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import { ASSIGNABLE_ROLES, needsCatalogs, type AccessOptions, type AccessUser } from "@/lib/accessAdmin";
import {
  EMPTY_SELECTION,
  MSG_SELECT_ORGANIZATION,
  clearCatalogs,
  keepOnly,
  planGrants,
  removeOrganization,
  runGrants,
  selectOrganization,
  setOrganizationCatalogs,
  summarizeGrants,
  toggleOrganization,
  type GrantSelection,
  type GrantSummary,
} from "@/lib/grantMultiple";
import { AccessApiError, grantOrganization } from "@/services/access";
import Alert from "@/components/ui/Alert";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

interface GrantAccessDialogProps {
  user: Pick<AccessUser, "usuario_id" | "email"> | null;
  options: AccessOptions;
  // Organizaciones donde el usuario ya tiene acceso: no se ofrecen (se edita su rol, no se concede otra vez).
  excludeOrganizationIds: string[];
  onClose: () => void;
  // Todo concedido: cierra y refresca. Recibe el mensaje de exito.
  onDone: (message: string) => void;
  // Solo algunas organizaciones se concedieron: el dialogo sigue abierto, pero la tabla ya debe refrescarse.
  onPartial?: () => void;
}

const describeError = (error: unknown) => (error instanceof AccessApiError ? error.message : "Ocurrió un error inesperado.");

// Conceder acceso a UNA o VARIAS organizaciones con el MISMO rol. Cada organizacion se concede con la peticion de siempre (sin endpoint nuevo), una por una, y el resultado se
// informa organizacion por organizacion.
export default function GrantAccessDialog({ user, options, excludeOrganizationIds, onClose, onDone, onPartial }: GrantAccessDialogProps) {
  const organizations = useMemo(
    () => options.organizations.filter((org) => !excludeOrganizationIds.includes(org.organizacion_id)),
    [options.organizations, excludeOrganizationIds]
  );

  const [selection, setSelection] = useState<GrantSelection>(() =>
    organizations.length === 1 ? selectOrganization(EMPTY_SELECTION, organizations[0].organizacion_id) : EMPTY_SELECTION
  );
  const [initialSelection] = useState(selection);
  const [rol, setRol] = useState<string>("VIEWER");
  const [touched, setTouched] = useState(false);
  const [saving, setSaving] = useState(false);
  const [outcome, setOutcome] = useState<GrantSummary | null>(null);
  // Evita un segundo envio aunque se pulse dos veces antes de que React deshabilite el boton.
  const inFlight = useRef(false);

  // Solo organizaciones que siguen ofreciendose (tras conceder o refrescar no queda estado huerfano).
  const current = useMemo(() => keepOnly(selection, organizations.map((org) => org.organizacion_id)), [selection, organizations]);

  const unsaved = useUnsavedChanges({ dirty: rol !== "VIEWER" || JSON.stringify(current) !== JSON.stringify(initialSelection), busy: saving });

  const scoped = needsCatalogs(rol);
  const plan = planGrants({ scoped, organizations, selection: current });
  const chosen = current.organizationIds
    .map((id) => organizations.find((org) => org.organizacion_id === id))
    .filter((org): org is (typeof organizations)[number] => org !== undefined);
  const noOrganization = current.organizationIds.length === 0;

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();

    if (inFlight.current || !user || plan.problem) {
      return;
    }

    inFlight.current = true;
    setSaving(true);
    setOutcome(null);

    try {
      const results = await runGrants(
        plan.entries,
        (entry) => grantOrganization({ usuarioId: user.usuario_id, organizacionId: entry.organizacionId, rol, catalogoIds: entry.catalogoIds }),
        describeError
      );
      const summary = summarizeGrants(results, plan.skipped);

      if (summary.kind === "success") {
        onDone(summary.message);
        return;
      }

      // Parcial o total: el dialogo sigue abierto con lo que fallo (lo ya concedido sale de la seleccion para no repetirlo).
      setOutcome(summary);

      if (summary.kind === "partial") {
        setSelection((previous) => summary.succeededIds.reduce((state, id) => removeOrganization(state, id), previous));
        onPartial?.();
      }
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  }

  return (
    <Modal
      open={user !== null}
      size="lg"
      title="Conceder acceso"
      description={user ? <span className="break-all">{user.email}</span> : undefined}
      // No se cierra mientras hay peticiones en curso (evita dudas sobre lo que ya se envio).
      busy={saving}
      onClose={() => unsaved.request(onClose)}
    >
      {organizations.length === 0 ? (
        <p className="text-sm text-muted">Esta persona ya tiene acceso a todas las organizaciones que puedes administrar.</p>
      ) : (
        <form onSubmit={handleSubmit}>
          <div className="max-h-[55vh] space-y-4 overflow-y-auto pr-1 [@media(max-height:44rem)]:max-h-none" inert={saving}>
            <FormField label="Organizaciones" htmlFor="grant_org" required error={touched && noOrganization ? MSG_SELECT_ORGANIZATION : null}>
              <MultiSelect
                id="grant_org"
                options={organizations.map((org) => ({ value: org.organizacion_id, label: org.nombre }))}
                selected={current.organizationIds}
                onToggle={(id) => {
                  setTouched(true);
                  setSelection((previous) => toggleOrganization(previous, id));
                }}
                placeholder="Seleccionar organizaciones"
                noun="organización"
                nounPlural="organizaciones"
                invalid={touched && noOrganization}
                disabled={saving}
              />
            </FormField>

            <FormField label="Rol" htmlFor="grant_rol" required hint="Se aplica a todas las organizaciones seleccionadas.">
              <select
                id="grant_rol"
                value={rol}
                disabled={saving}
                onChange={(event) => {
                  setRol(event.target.value);
                  setSelection((previous) => clearCatalogs(previous));
                }}
                className={inputClass}
              >
                {ASSIGNABLE_ROLES.map((role) => (
                  <option key={role} value={role}>
                    {role}
                  </option>
                ))}
              </select>
            </FormField>

            {scoped ? (
              <FormField label="Catálogos" required hint="Selecciona al menos uno en cada organización. Solo verá y usará los elegidos.">
                {chosen.length === 0 ? (
                  <p className="text-sm text-muted">Elige primero una o más organizaciones.</p>
                ) : (
                  <div className="space-y-4">
                    {chosen.map((org) => (
                      <section key={org.organizacion_id} aria-label={`Catálogos de ${org.nombre}`}>
                        <h3 className="mb-2 border-b border-line pb-1 text-sm font-semibold text-ink">{org.nombre}</h3>

                        <CatalogPicker
                          idPrefix={`grant-cat-${org.organizacion_id}`}
                          catalogs={org.catalogs}
                          selected={current.catalogsByOrganization[org.organizacion_id] ?? []}
                          onChange={(ids) => setSelection((previous) => setOrganizationCatalogs(previous, org.organizacion_id, ids))}
                        />
                      </section>
                    ))}
                  </div>
                )}
              </FormField>
            ) : (
              <p className="rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-sm text-primary">Todos los catálogos de cada organización seleccionada</p>
            )}

            {plan.problem && !noOrganization && <p className="text-xs text-muted">{plan.problem}</p>}

            {outcome && (
              <Alert tone="danger">
                <p className="font-medium">{outcome.message}</p>

                <ul className="mt-1 list-disc space-y-0.5 pl-5">
                  {outcome.failed.map((result) => (
                    <li key={result.organizacionId}>
                      <span className="font-medium">{result.nombre}</span>
                      {result.error ? `: ${result.error}` : ""}
                    </li>
                  ))}
                </ul>
              </Alert>
            )}
          </div>

          <div className={modalFooterClass}>
            <ButtonGroup>
              <button type="button" onClick={() => unsaved.request(onClose)} disabled={saving} className={btnSecondary}>
                <X className="h-4 w-4" aria-hidden="true" />
                Cancelar
              </button>

              <LoadingButton type="submit" icon={<Check className="h-4 w-4" aria-hidden="true" />} loading={saving} loadingLabel="Concediendo..." disabled={plan.problem !== null}>
                Conceder acceso
              </LoadingButton>
            </ButtonGroup>
          </div>
        </form>
      )}

      <UnsavedChangesDialog {...unsaved.dialog} />
    </Modal>
  );
}
