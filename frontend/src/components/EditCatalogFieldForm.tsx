"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useState } from "react";

import FormField, { inputClass } from "@/components/ui/FormField";
import SectionCard from "@/components/ui/SectionCard";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import CalculatedFormulaEditor from "@/components/CalculatedFormulaEditor";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import { authFetch } from "@/lib/authFetch";
import {
  MSG_CALCULATED_CONVERSION,
  MSG_CALCULATED_NOT_CAPTURED,
  buildFormula,
  draftFromFormula,
  emptyDraft,
  formulaSummary,
  resultTypeOf,
  validateDraft,
} from "@/lib/calculatedFields";
import {
  FIELD_TYPES,
  MSG_TYPE_LOCKED,
  MSG_TYPE_REPAIR,
  fieldTypeLabel,
  typeToSend,
  typesCompatibleWith,
  type TypeLock,
} from "@/lib/fieldTypes";
import type { CatalogField } from "@/services/catalogSchema";

interface EditCatalogFieldFormProps {
  organizationId: string;
  catalogId: string;
  field: CatalogField;
  // Estado del tipo segun la tabla fisica (lo calcula la pagina con table-status): free = sin columna aun; locked = ya tiene columna, solo lectura;
  // repair = la columna existe con otro tipo, solo se puede volver a uno compatible con ella (`physicalType`).
  typeLock?: TypeLock;
  physicalType?: string | null;
  // Campos del catalogo: las formulas de un campo calculado los referencian por campo_id.
  fields?: CatalogField[];
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function EditCatalogFieldForm({
  organizationId,
  catalogId,
  field,
  typeLock = "free",
  physicalType = null,
  fields = [],
}: EditCatalogFieldFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Un campo calculado se edita (etiqueta, orden y formula) pero NO se convierte en normal ni al reves: el backend lo bloquea con 409. VIEWER y EDITOR no llegan aqui; la formula
  // solo la reciben ADMIN y SUPER_ADMIN.
  const isCalculated = field.calculado === true;
  const formula = field.calculo ?? null;
  const [draft, setDraft] = useState(() => (formula ? draftFromFormula(formula) : emptyDraft()));
  const formulaChanged = formula !== null && JSON.stringify(buildFormula(draft)) !== JSON.stringify(buildFormula(draftFromFormula(formula)));
  const nameOf = (campoId: string) => fields.find((item) => item.campo_id === campoId)?.nombre_campo ?? campoId;

  async function handleSubmit(
    event: FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    setSaving(true);
    setError(null);

    try {
      const form = event.currentTarget;
      const formData = new FormData(form);

      let payload: Record<string, unknown>;

      if (isCalculated) {
        // Etiqueta, orden y (si cambio) la formula. Sin tipo (lo decide la formula) ni obligatorio (siempre false).
        if (formulaChanged) {
          const problems = validateDraft(draft, fields);

          if (problems.length > 0) {
            setError(problems[0]);
            setSaving(false);
            return;
          }
        }

        payload = {
          etiqueta: String(formData.get("etiqueta") || ""),
          orden: Number(formData.get("orden") || field.orden),
          ...(formulaChanged ? { calculo: buildFormula(draft) } : {}),
        };
      } else {
        payload = {
          etiqueta: String(formData.get("etiqueta") || ""),
          // Con el tipo bloqueado el select va deshabilitado (no viaja en el formulario): se envia el actual. El backend lo exige igual.
          tipo: typeToSend(typeLock, field.tipo, String(formData.get("tipo") || "")),
          obligatorio: formData.get("obligatorio") === "on",
          orden: Number(formData.get("orden") || field.orden),
        };
      }

      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/fields/${field.campo_id}`,
        {
          method: "PUT",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify(payload),
        }
      );

      if (!response.ok) {
        const errorData = await response.json();

        throw new Error(
          errorData.detail || "No se pudo actualizar el campo"
        );
      }

      router.push(
        `/organizations/${organizationId}/catalogs/${catalogId}/fields`
      );

      router.refresh();

    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Ocurrió un error inesperado"
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      <SectionCard title="Definición del campo">
        <div className="grid gap-5 sm:grid-cols-2">

          <FormField
            label="Nombre del campo (columna en BigQuery)"
            htmlFor="nombre_campo_actual"
            hint="No se puede cambiar: ya es el nombre de la columna física."
            className="sm:col-span-2"
          >
            <input
              id="nombre_campo_actual"
              type="text"
              value={field.nombre_campo}
              disabled
              readOnly
              className={inputClass}
            />
          </FormField>

          <FormField label="Etiqueta visible" htmlFor="etiqueta" required>
            <input
              id="etiqueta"
              name="etiqueta"
              type="text"
              required
              defaultValue={field.etiqueta}
              className={inputClass}
            />
          </FormField>

          <FormField
            label="Orden"
            htmlFor="orden"
            required
          >
            <input
              id="orden"
              name="orden"
              type="number"
              required
              min={1}
              defaultValue={field.orden}
              className={inputClass}
            />
          </FormField>

          {isCalculated ? (
            <>
              <FormField
                label="Tipo resultante"
                htmlFor="tipo"
                hint="Lo determina la fórmula; no se puede cambiar a mano."
                className="sm:col-span-2"
              >
                <div className="flex items-center gap-3">
                  <input
                    id="tipo"
                    type="text"
                    readOnly
                    disabled
                    value={fieldTypeLabel((formulaChanged ? resultTypeOf(draft, fields) : null) ?? field.tipo)}
                    className={inputClass}
                  />
                  <CalculatedBadge />
                </div>
              </FormField>

              <div className="space-y-1 sm:col-span-2">
                <div className="flex items-center gap-2">
                  <input id="obligatorio" type="checkbox" checked={false} disabled readOnly className="h-4 w-4 rounded border-line accent-primary" />
                  <label htmlFor="obligatorio" className="text-sm font-medium text-muted">
                    Obligatorio
                  </label>
                </div>
                <p className="text-xs text-muted">{MSG_CALCULATED_NOT_CAPTURED}</p>
              </div>
            </>
          ) : (
            <>
              <FormField
                label="Tipo"
                htmlFor="tipo"
                required
                hint={typeLock === "locked" ? MSG_TYPE_LOCKED : typeLock === "repair" ? MSG_TYPE_REPAIR : "Podrás cambiarlo mientras la tabla física no tenga esta columna."}
                className="sm:col-span-2"
              >
                <select
                  id="tipo"
                  name="tipo"
                  required
                  disabled={typeLock === "locked"}
                  defaultValue={field.tipo.toUpperCase()}
                  className={inputClass}
                >
                  {(typeLock === "repair" && physicalType ? [...typesCompatibleWith(physicalType)] : [...FIELD_TYPES]).map((type) => (
                    <option key={type} value={type}>
                      {fieldTypeLabel(type)}
                    </option>
                  ))}
                </select>
              </FormField>

              <div className="flex items-center gap-2 sm:col-span-2">
                <input
                  id="obligatorio"
                  name="obligatorio"
                  type="checkbox"
                  defaultChecked={field.obligatorio}
                  className="h-4 w-4 rounded border-line accent-primary"
                />

                <label
                  htmlFor="obligatorio"
                  className="text-sm font-medium text-ink"
                >
                  Obligatorio
                </label>
              </div>
            </>
          )}

        </div>
      </SectionCard>

      {isCalculated && (
        <SectionCard
          title="Fórmula"
          description={formula ? `Actual: ${formulaSummary(formula, nameOf)}` : undefined}
        >
          {formula ? (
            <CalculatedFormulaEditor fields={fields} draft={draft} onChange={setDraft} disabled={saving} idPrefix="edit-calc" />
          ) : (
            <p className="text-sm text-muted">La fórmula solo la ven y la editan los administradores.</p>
          )}

          <p className="mt-3 text-xs text-muted">{MSG_CALCULATED_CONVERSION}</p>
        </SectionCard>
      )}

      {error && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft p-4 text-sm text-danger">
          {error}
        </div>
      )}

      <div className="flex justify-end gap-3">

        <button
          type="button"
          onClick={() => router.push(`/organizations/${organizationId}/catalogs/${catalogId}/fields`)}
          disabled={saving}
          className={btnSecondary}
        >
          Cancelar
        </button>

        <button
          type="submit"
          disabled={saving}
          className={btnPrimary}
        >
          {saving ? "Guardando..." : "Guardar cambios"}
        </button>

      </div>
    </form>
  );
}
