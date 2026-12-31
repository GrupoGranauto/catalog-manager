"use client";

import { Save, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { FormEvent, useRef, useState } from "react";

import CalculatedFormulaEditor from "@/components/CalculatedFormulaEditor";
import FieldAdditionalSettings from "@/components/FieldAdditionalSettings";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import FormField, { inputClass } from "@/components/ui/FormField";
import FormActions from "@/components/ui/FormActions";
import LoadingButton from "@/components/ui/LoadingButton";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import SectionCard from "@/components/ui/SectionCard";
import { btnSecondary } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import {
  MSG_CALCULATED_CONVERSION,
  buildFormula,
  draftFromFormula,
  emptyDraft,
  formulaSummary,
  resultTypeOf,
} from "@/lib/calculatedFields";
import { submitFieldEdit } from "@/lib/fieldEdit";
import { MAX_FIELD_DESCRIPTION, MSG_DESCRIPTION_FAILED, descriptionChanged, descriptionPath, descriptionRemaining } from "@/lib/fieldDescription";
import { userDetail } from "@/lib/friendlyMessages";
import { useFieldProblems } from "@/lib/useFieldProblems";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import {
  FIELD_TYPES,
  isImageType,
  MSG_TYPE_LOCKED,
  MSG_TYPE_REPAIR,
  fieldTypeLabel,
  typesCompatibleWith,
  type TypeLock,
} from "@/lib/fieldTypes";
import { isObjectivesCatalog } from "@/lib/catalogType";
import { blockedTypeChanges } from "@/lib/objectiveRequirements";
import { requiredTypeName } from "@/lib/structureErrors";
import type { FieldProtection } from "@/lib/imageProtection";
import type { CatalogField } from "@/services/catalogSchema";
import Alert from "@/components/ui/Alert";

interface EditCatalogFieldFormProps {
  organizationId: string;
  catalogId: string;
  // Tipo del catalogo (`normal` | `objetivos`): con objetivos, el unico campo requerido de su tipo no puede cambiar a un tipo que deje ese requisito en cero (el backend lo rechaza igual con 409).
  catalogType?: string | null;
  field: CatalogField;
  // Estado del tipo segun la tabla fisica (lo calcula la pagina con table-status): free = sin columna aun; locked = ya tiene columna, solo lectura;
  // repair = la columna existe con otro tipo, solo se puede volver a uno compatible con ella (`physicalType`).
  typeLock?: TypeLock;
  physicalType?: string | null;
  // Campos del catalogo: las formulas de un campo calculado los referencian por campo_id.
  fields?: CatalogField[];
  // Proteccion del campo (no se puede eliminar; en objetivos tampoco cambiar su tipo a uno que rompa el requisito). Se representa y, en objetivos, desactiva las opciones de tipo que lo romperian.
  protection?: FieldProtection | null;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Misma estructura que el constructor de campos: «Información del campo» (lo esencial), la formula de un calculado y «Configuración adicional» (Obligatorio, orden, configuracion
// avanzada). Guardar es una sola solicitud PUT; un cambio de orden toma la fila de control de estructura y puede tardar varios segundos, asi que el guardado muestra su loader.
export default function EditCatalogFieldForm({
  organizationId,
  catalogId,
  catalogType,
  field,
  typeLock = "free",
  physicalType = null,
  fields = [],
  protection = null,
}: EditCatalogFieldFormProps) {
  const router = useRouter();

  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Un segundo envio (Enter repetido, doble clic antes de pintar) no arranca otro guardado.
  const busy = useRef(false);

  const [etiqueta, setEtiqueta] = useState(field.etiqueta);
  const [descripcion, setDescripcion] = useState(field.descripcion ?? "");
  const [tipo, setTipo] = useState(field.tipo.toUpperCase());
  const [obligatorio, setObligatorio] = useState(field.obligatorio);

  // Un campo calculado se edita (etiqueta, orden y formula) pero NO se convierte en normal ni al reves: el backend lo bloquea con 409. VIEWER y EDITOR no llegan aqui; la formula
  // solo la reciben ADMIN y SUPER_ADMIN.
  const isCalculated = field.calculado === true;
  // El cruce con otro catalogo no se edita aqui (se quita y se vuelve a crear): solo etiqueta y orden.
  const formula = field.calculo && field.calculo.op !== "LOOKUP" ? field.calculo : null;
  const [draft, setDraft] = useState(() => (formula ? draftFromFormula(formula) : emptyDraft()));
  const formulaChanged = formula !== null && JSON.stringify(buildFormula(draft)) !== JSON.stringify(buildFormula(draftFromFormula(formula)));
  const nameOf = (campoId: string) => fields.find((item) => item.campo_id === campoId)?.nombre_campo ?? campoId;
  const fieldsPath = `/organizations/${organizationId}/catalogs/${catalogId}/fields`;
  const locked = saving || saved;
  const formRef = useRef<HTMLFormElement>(null);
  const fieldProblems = useFieldProblems(formRef);
  // D8: hasta que exista el alta con imagen no se activa «Obligatorio» en una imagen. Lo ya configurado se conserva y se puede desactivar.
  const requiredBlocked = isImageType(tipo) && !(isImageType(field.tipo) && field.obligatorio);
  const required = !requiredBlocked && obligatorio;
  const unsaved = useUnsavedChanges({
    dirty:
      !saved &&
      (etiqueta !== field.etiqueta ||
        descripcion !== (field.descripcion ?? "") ||
        tipo !== field.tipo.toUpperCase() ||
        (!isCalculated && obligatorio !== field.obligatorio) ||
        formulaChanged),
    busy: saving,
  });

  // Objetivos: tipos a los que este campo NO puede cambiar porque dejarian en cero un requisito (es el unico campo contable de su tipo). Con dos del mismo tipo no se bloquea nada. Es una guia: el
  // backend rechaza igual con 409 OBJECTIVE_REQUIRED_FIELD (estado desactualizado, otro cliente). Un calculado no cuenta ni cambia de tipo a mano. `obligatorio` no interviene.
  const blockedTypes = isObjectivesCatalog({ tipo_catalogo: catalogType }) && !isCalculated ? blockedTypeChanges(fields, field.campo_id, FIELD_TYPES) : new Map<string, string>();
  const requiredHere = [...blockedTypes.values()][0] ?? null;

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (busy.current || saved || !fieldProblems.validate()) {
      return;
    }

    busy.current = true;
    setSaving(true);
    setError(null);

    try {
      const result = await submitFieldEdit(
        { isCalculated, etiqueta, currentOrden: field.orden, currentTipo: field.tipo, selectedTipo: tipo, obligatorio: required, typeLock, formulaChanged, draft, fields },
        (payload) =>
          authFetch(`${API_URL}/catalogs/${catalogId}/fields/${field.campo_id}`, {
            method: "PUT",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
          }),
      );

      if (result.outcome === "saved" && descriptionChanged(field.descripcion, descripcion)) {
        // La descripcion es funcional (no toca la tabla): va en su propia solicitud, despues de los demas cambios del campo.
        const response = await authFetch(`${API_URL}${descriptionPath(catalogId, field.campo_id)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ descripcion: descripcion.trim() === "" ? null : descripcion.trim() }),
        });

        if (!response.ok) {
          const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;

          setError(`${MSG_DESCRIPTION_FAILED}${typeof body?.detail === "string" ? ` ${userDetail(body.detail, "")}` : ""}`.trim());

          return;
        }
      }

      if (result.outcome === "saved") {
        // Solo con la confirmacion del backend: se muestra el exito y se vuelve a la lista.
        setSaved(true);
        unsaved.leave(() => {
          router.push(fieldsPath);
          router.refresh();
        });
        return;
      }

      setError(result.message);
    } finally {
      busy.current = false;
      setSaving(false);
    }
  }

  return (
    <form ref={formRef} onSubmit={handleSubmit} onChange={fieldProblems.clear} noValidate className="rounded-lg border border-line bg-surface" data-work-surface="fields-edit">
      <div className="space-y-6 p-5 sm:p-6">
      <LoadingOverlay active={saving} label="Guardando cambios...">
        <div className="space-y-6">
          <SectionCard title="Información del campo">
            <div className="grid gap-5 sm:grid-cols-2">

              <FormField
                label="Nombre del campo (columna en BigQuery)"
                htmlFor="nombre_campo_actual"
                hint="No se puede cambiar: ya es el nombre de la columna física."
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

              <FormField label="Etiqueta visible" htmlFor="etiqueta" required error={fieldProblems.problems.etiqueta}>
                <input
                  id="etiqueta"
                  name="etiqueta"
                  type="text"
                  required
                  disabled={locked}
                  value={etiqueta}
                  onChange={(event) => setEtiqueta(event.target.value)}
                  className={inputClass}
                />
              </FormField>

              <FormField
                label="Descripción"
                htmlFor="descripcion"
                hint={`Explica para qué sirve el campo; se muestra con un icono de información. ${descriptionRemaining(descripcion)} caracteres disponibles.`}
                className="sm:col-span-2"
              >
                <textarea
                  id="descripcion"
                  name="descripcion"
                  rows={2}
                  maxLength={MAX_FIELD_DESCRIPTION}
                  disabled={locked}
                  value={descripcion}
                  onChange={(event) => setDescripcion(event.target.value)}
                  className={inputClass}
                />
              </FormField>

              {isCalculated ? (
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
              ) : (
                <FormField
                  label="Tipo"
                  htmlFor="tipo"
                  required
                  hint={
                    typeLock === "locked"
                      ? MSG_TYPE_LOCKED
                      : typeLock === "repair"
                        ? MSG_TYPE_REPAIR
                        : requiredHere
                          ? `Es el único campo ${requiredTypeName(requiredHere)} requerido por el catálogo de objetivos: no se puede cambiar a un tipo que deje ese requisito sin cumplir.`
                          : "Podrás cambiarlo mientras la tabla física no tenga esta columna."
                  }
                  className="sm:col-span-2"
                >
                  <select
                    id="tipo"
                    name="tipo"
                    required
                    disabled={typeLock === "locked" || locked}
                    value={tipo}
                    onChange={(event) => setTipo(event.target.value)}
                    className={inputClass}
                  >
                    {(typeLock === "repair" && physicalType ? [...typesCompatibleWith(physicalType)] : [...FIELD_TYPES]).map((type) => (
                      <option key={type} value={type} disabled={blockedTypes.has(type)}>
                        {fieldTypeLabel(type)}
                        {blockedTypes.has(type) ? " — no disponible" : ""}
                      </option>
                    ))}
                  </select>
                </FormField>
              )}

            </div>
          </SectionCard>

          {isCalculated && (
            <SectionCard
              title="Fórmula"
              description={field.calculo ? `Actual: ${formulaSummary(field.calculo, nameOf)}` : undefined}
            >
              {formula ? (
                <CalculatedFormulaEditor fields={fields} draft={draft} onChange={setDraft} disabled={locked} idPrefix="edit-calc" />
              ) : (
                <p className="text-sm text-muted">
                  {field.calculo?.op === "LOOKUP" ? "Para cambiar el cruce, quita este campo y créalo de nuevo." : "La fórmula solo la ven y la editan los administradores."}
                </p>
              )}

              <p className="mt-3 text-xs text-muted">{MSG_CALCULATED_CONVERSION}</p>
            </SectionCard>
          )}

          <SectionCard title="Configuración adicional">
            <FieldAdditionalSettings
              requiredId="obligatorio"
              calculated={isCalculated}
              obligatorio={required}
              imageBlocked={requiredBlocked}
              onObligatorioChange={setObligatorio}
              disabled={locked}
              protection={protection}
            />
          </SectionCard>
        </div>
      </LoadingOverlay>

      {error && (
        <Alert tone="danger">
          {error}
        </Alert>
      )}

      {saved && (
        <Alert tone="success">
          Cambios guardados. Volviendo a la lista de campos...
        </Alert>
      )}

      </div>

      <FormActions card>

        <button
          type="button"
          onClick={() => unsaved.request(() => router.push(fieldsPath))}
          disabled={saving}
          className={btnSecondary}
        >
          <X className="h-4 w-4" aria-hidden="true" />
          Cancelar
        </button>

        <LoadingButton type="submit" icon={<Save className="h-4 w-4" aria-hidden="true" />} loading={saving} loadingLabel="Guardando cambios..." disabled={saved}>
          Guardar
        </LoadingButton>

      </FormActions>

      <UnsavedChangesDialog {...unsaved.dialog} />
    </form>
  );
}
