import CalculatedFormulaEditor from "@/components/CalculatedFormulaEditor";
import FieldAdditionalSettings from "@/components/FieldAdditionalSettings";
import Card from "@/components/ui/Card";
import FormField, { inputClass } from "@/components/ui/FormField";
import SegmentedControl from "@/components/ui/SegmentedControl";
import type { CalculableField } from "@/lib/calculatedFields";
import { KIND_LABEL, withKind, type FieldKind, type FieldRow, type RowProblems } from "@/lib/fieldBuilder";
import { FIELD_TYPES, fieldTypeLabel, isImageType } from "@/lib/fieldTypes";
import Alert from "@/components/ui/Alert";
import { REFERENCE_TYPE } from "@/lib/referenceFields";
import type { ReactNode } from "react";

interface CatalogFieldEditorProps {
  row: FieldRow;
  // Posicion en la lista (solo para el titulo).
  position: number;
  // Campos que una formula puede usar: los del catalogo y los normales del lote.
  fields: readonly CalculableField[];
  // Solo oculta la eleccion Normal/Calculado mientras el backend no tenga la funcion habilitada; el backend decide.
  calculatedEnabled: boolean;
  // El campo ya se creo o el guardado esta en curso.
  disabled?: boolean;
  // Errores de validacion para mostrar junto a cada control (solo despues de intentar crear).
  problems?: RowProblems;
  onChange: (changes: Partial<FieldRow>) => void;
  // Ofrece «Referencia» en el selector de tipo (CAT-LOOKUP habilitado y un solo campo en la lista).
  referenceAllowed?: boolean;
  // Catalogo de origen y campo que se muestra; se dibuja bajo el tipo cuando es Referencia.
  referenceSettings?: ReactNode;
}

const KIND_OPTIONS = (Object.keys(KIND_LABEL) as FieldKind[]).map((value) => ({ value, label: KIND_LABEL[value] }));

// Panel derecho: la configuracion del campo seleccionado, en dos bloques como la pantalla de edicion: «Información del campo» (modalidad, nombre, etiqueta, tipo) y «Configuración adicional»
// (Obligatorio y configuracion avanzada). Un campo calculado agrega su bloque de formula. Reutiliza el editor de formulas y la logica de campos calculados tal cual.
export default function CatalogFieldEditor({ row, position, fields, calculatedEnabled, disabled = false, problems = {}, onChange, referenceAllowed = false, referenceSettings }: CatalogFieldEditorProps) {
  const locked = disabled || row.status === "saving" || row.status === "done";
  const calculated = row.kind === "calculated";
  const kindLabelId = `kind-label-${row.id}`;
  // Validacion previa (en el navegador) o, si no hay, el error del servidor asociado a ese control.
  const serverError = (control: "nombre" | "tipo" | "etiqueta" | "formula") => row.issues?.[control] ?? (row.errorField === control ? row.error : undefined);
  const nameError = problems.nombre ?? serverError("nombre");
  const labelError = problems.etiqueta ?? serverError("etiqueta");
  const typeError = serverError("tipo");
  const formulaError = problems.formula ?? serverError("formula");
  const generalError = row.issues ? row.issues.general : row.error && !row.errorField ? row.error : undefined;

  return (
    <Card className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h2 className="text-base font-semibold text-ink">Campo {position}</h2>

        {row.status === "done" && <p className="text-sm font-medium text-success">Campo creado</p>}
        {row.status === "saving" && <p className="text-sm text-muted">Guardando...</p>}
      </div>

      {/* Un error del servidor asociado a un control sale junto a ese control; el que no se puede asociar, aqui, completo. */}
      {generalError && (
        <Alert tone="danger">
          {generalError}
        </Alert>
      )}

      <section aria-labelledby={`info-title-${row.id}`} className="space-y-5">
        <h3 id={`info-title-${row.id}`} className="text-sm font-semibold text-ink">
          Información del campo
        </h3>

        {calculatedEnabled && (
          <div className="space-y-2">
            <span id={kindLabelId} className="block text-[13px] font-medium text-secondary">
              Modalidad
            </span>

            <SegmentedControl
              value={row.kind}
              onChange={(kind) => onChange(withKind(row, kind))}
              options={KIND_OPTIONS}
              disabled={locked}
              ariaLabelledBy={kindLabelId}
            />
          </div>
        )}

        <div className="grid gap-5 sm:grid-cols-2">
          <FormField label="Nombre interno" htmlFor={`nombre-${row.id}`} required error={nameError} hint="Es el nombre de la columna en BigQuery y no se puede cambiar después.">
            <input
              id={`nombre-${row.id}`}
              type="text"
              required
              disabled={locked}
              pattern="[A-Za-z][A-Za-z0-9_]{0,63}"
              title="Empieza con una letra; solo letras sin acentos, números y guion bajo (máximo 64)"
              placeholder="NUM_EMPLEADO"
              value={row.nombre_campo}
              aria-invalid={nameError ? true : undefined}
              onChange={(event) => onChange({ nombre_campo: event.target.value })}
              className={inputClass}
            />
          </FormField>

          <FormField label="Etiqueta visible" htmlFor={`etiqueta-${row.id}`} required error={labelError}>
            <input
              id={`etiqueta-${row.id}`}
              type="text"
              required
              disabled={locked}
              placeholder="Num Empleado"
              value={row.etiqueta}
              aria-invalid={labelError ? true : undefined}
              onChange={(event) => onChange({ etiqueta: event.target.value })}
              className={inputClass}
            />
          </FormField>

          {/* En un campo calculado el tipo lo determina la operacion y se muestra (solo lectura) en el bloque del calculo: aqui no se repite. */}
          {!calculated && (
            <FormField label="Tipo" htmlFor={`tipo-${row.id}`} required error={typeError} className="sm:col-span-2">
              <select
                id={`tipo-${row.id}`}
                required
                disabled={locked}
                value={row.tipo}
                aria-invalid={typeError ? true : undefined}
                onChange={(event) => onChange({ tipo: event.target.value })}
                className={inputClass}
              >
                {FIELD_TYPES.map((type) => (
                  <option key={type} value={type}>
                    {fieldTypeLabel(type)}
                  </option>
                ))}
                {referenceAllowed && <option value={REFERENCE_TYPE}>Referencia</option>}
              </select>
            </FormField>
          )}
        </div>

        {referenceSettings}
      </section>

      {calculated && (
        <section className="space-y-2 border-t border-line pt-5">
          <p className="text-xs text-muted">Puede usar los campos ya creados en este catálogo y los campos normales de esta lista.</p>

          <CalculatedFormulaEditor fields={fields} draft={row.draft} onChange={(draft) => onChange({ draft })} disabled={locked} idPrefix={`calc-${row.id}`} />

          {formulaError && (
            <p role="alert" className="text-xs text-danger">
              {formulaError}
            </p>
          )}
        </section>
      )}

      <section aria-labelledby={`extra-title-${row.id}`} className="space-y-4 border-t border-line pt-5">
        <h3 id={`extra-title-${row.id}`} className="text-sm font-semibold text-ink">
          Configuración adicional
        </h3>

        <FieldAdditionalSettings
          requiredId={`obligatorio-${row.id}`}
          calculated={calculated}
          imageBlocked={!calculated && isImageType(row.tipo)}
          obligatorio={row.obligatorio}
          onObligatorioChange={(value) => onChange({ obligatorio: value })}
          disabled={locked}
        />
      </section>
    </Card>
  );
}
