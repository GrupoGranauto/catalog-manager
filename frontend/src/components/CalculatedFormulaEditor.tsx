"use client";

import { Plus, X } from "lucide-react";

import FormField, { inputClass } from "@/components/ui/FormField";
import {
  CALCULATED_OPERATIONS,
  CONCAT_SEPARATORS,
  MAX_CONCAT_PARTS,
  OPERATION_LABELS,
  SEPARATOR_LABELS,
  eligibleFields,
  isArithmetic,
  resultTypeOf,
  transitionDraft,
  type CalculableField,
  type CalculatedOperation,
  type ConcatPartDraft,
  type ConcatSeparator,
  type FormulaDraft,
  type OperandDraft,
} from "@/lib/calculatedFields";

interface CalculatedFormulaEditorProps {
  // Campos del catalogo (las formulas referencian campo_id): solo los normales y compatibles se ofrecen como operando.
  fields: readonly CalculableField[];
  draft: FormulaDraft;
  onChange: (draft: FormulaDraft) => void;
  disabled?: boolean;
  idPrefix: string;
}

// Editor de la formula de un campo calculado: operaciones fijas y operandos elegidos de listas (sin texto libre ni SQL). El tipo resultante se muestra de solo lectura;
// el backend es la autoridad y lo vuelve a inferir al guardar.
export default function CalculatedFormulaEditor({
  fields,
  draft,
  onChange,
  disabled = false,
  idPrefix,
}: CalculatedFormulaEditorProps) {
  const options = eligibleFields(draft.op, fields);
  const resultType = resultTypeOf(draft, fields);

  function changeOperation(op: CalculatedOperation) {
    // Se conserva lo que sigue siendo valido para la nueva operacion (p. ej. PRECIO y CANTIDAD al pasar de multiplicar a sumar); el resto se limpia.
    onChange(transitionDraft(draft, op, fields));
  }

  const fieldSelect = (
    id: string,
    value: string,
    onValue: (value: string) => void,
    placeholder: string,
    ariaLabel?: string,
  ) => (
    <select
      id={id}
      aria-label={ariaLabel}
      value={value}
      disabled={disabled}
      onChange={(event) => onValue(event.target.value)}
      className={inputClass}
    >
      <option value="">{placeholder}</option>
      {options.map((field) => (
        <option key={field.campo_id} value={field.campo_id}>
          {field.nombre_campo} ({field.tipo})
        </option>
      ))}
    </select>
  );

  function setPart(index: number, part: ConcatPartDraft) {
    onChange({ ...draft, parts: draft.parts.map((item, position) => (position === index ? part : item)) });
  }

  function removePart(index: number) {
    onChange({ ...draft, parts: draft.parts.filter((_, position) => position !== index) });
  }

  function setOperand(side: "left" | "right", operand: OperandDraft) {
    onChange({ ...draft, [side]: operand });
  }

  function operandControl(side: "left" | "right", label: string) {
    const operand = draft[side];
    const id = `${idPrefix}-${side}`;

    return (
      <div className="space-y-2" key={side}>
        <FormField label={label} htmlFor={`${id}-kind`}>
          <select
            id={`${id}-kind`}
            value={operand.kind}
            disabled={disabled}
            onChange={(event) =>
              setOperand(side, event.target.value === "number" ? { kind: "number", text: "" } : { kind: "field", campoId: "" })
            }
            className={inputClass}
          >
            <option value="field">Campo numérico</option>
            <option value="number">Valor numérico</option>
          </select>
        </FormField>

        {operand.kind === "field" ? (
          <div>
            <label htmlFor={id} className="sr-only">
              {label}: campo
            </label>
            {fieldSelect(id, operand.campoId, (campoId) => setOperand(side, { kind: "field", campoId }), "Elige un campo")}
          </div>
        ) : (
          <div>
            <label htmlFor={id} className="sr-only">
              {label}: valor
            </label>
            <input
              id={id}
              type="text"
              inputMode="decimal"
              disabled={disabled}
              value={operand.text}
              placeholder="Ej. 1.16"
              onChange={(event) => setOperand(side, { kind: "number", text: event.target.value })}
              className={inputClass}
            />
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-4 rounded-lg border border-line bg-hover/40 p-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Operación" htmlFor={`${idPrefix}-op`} required>
          <select
            id={`${idPrefix}-op`}
            value={draft.op}
            disabled={disabled}
            onChange={(event) => changeOperation(event.target.value as CalculatedOperation)}
            className={inputClass}
          >
            {CALCULATED_OPERATIONS.map((op) => (
              <option key={op} value={op}>
                {OPERATION_LABELS[op]}
              </option>
            ))}
          </select>
        </FormField>

        <FormField
          label="Tipo resultante"
          htmlFor={`${idPrefix}-result`}
          hint="Lo determina la operación; no se elige."
        >
          <input
            id={`${idPrefix}-result`}
            type="text"
            readOnly
            disabled
            value={resultType ?? "—"}
            className={inputClass}
          />
        </FormField>
      </div>

      {draft.op === "AGE" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Campo origen (fecha de nacimiento)" htmlFor={`${idPrefix}-source`} required>
            {fieldSelect(`${idPrefix}-source`, draft.source, (source) => onChange({ ...draft, source }), "Elige un campo de fecha")}
          </FormField>

          <FormField
            label="Fecha de referencia"
            htmlFor={`${idPrefix}-reference`}
            hint="Por defecto es hoy; la edad se calcula al consultar."
          >
            {fieldSelect(
              `${idPrefix}-reference`,
              draft.reference,
              (reference) => onChange({ ...draft, reference }),
              "Hoy",
            )}
          </FormField>
        </div>
      )}

      {draft.op === "YEARS_MONTHS" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Fecha inicial" htmlFor={`${idPrefix}-source`} required>
            {fieldSelect(`${idPrefix}-source`, draft.source, (source) => onChange({ ...draft, source }), "Elige un campo de fecha")}
          </FormField>

          <FormField label="Fecha final" htmlFor={`${idPrefix}-reference`} hint="Si no eliges un campo, se usa hoy. Se calcula al consultar.">
            {fieldSelect(`${idPrefix}-reference`, draft.reference, (reference) => onChange({ ...draft, reference }), "Hasta hoy")}
          </FormField>
        </div>
      )}

      {draft.op === "DATE_DIFF" && (
        <div className="grid gap-4 sm:grid-cols-3">
          <FormField label="Fecha inicial" htmlFor={`${idPrefix}-source`} required>
            {fieldSelect(`${idPrefix}-source`, draft.source, (source) => onChange({ ...draft, source }), "Elige un campo de fecha")}
          </FormField>

          <FormField label="Fecha final" htmlFor={`${idPrefix}-reference`} hint="Si no eliges un campo, se usa hoy.">
            {fieldSelect(
              `${idPrefix}-reference`,
              draft.reference,
              (reference) => onChange({ ...draft, reference }),
              "Hasta hoy",
            )}
          </FormField>

          <FormField label="Unidad" htmlFor={`${idPrefix}-unit`}>
            <select id={`${idPrefix}-unit`} disabled value="DAY" className={inputClass}>
              <option value="DAY">Días</option>
            </select>
          </FormField>
        </div>
      )}

      {draft.op === "CONCAT" && (
        <div className="space-y-3">
          <p className="text-[13px] font-medium text-secondary">
            Partes del texto (hasta {MAX_CONCAT_PARTS})
          </p>

          <ol className="space-y-2">
            {draft.parts.map((part, index) => (
              <li key={index} className="flex items-center gap-2">
                <span className="w-6 shrink-0 text-xs text-muted">{index + 1}.</span>

                <select
                  aria-label={`Tipo de la parte ${index + 1}`}
                  value={part.kind}
                  disabled={disabled}
                  onChange={(event) =>
                    setPart(index, event.target.value === "sep" ? { kind: "sep", sep: " " } : { kind: "field", campoId: "" })
                  }
                  className={`${inputClass} max-w-[9rem]`}
                >
                  <option value="field">Campo</option>
                  <option value="sep">Separador</option>
                </select>

                {part.kind === "field" ? (
                  <div className="flex-1">
                    {fieldSelect(
                      `${idPrefix}-part-${index}`,
                      part.campoId,
                      (campoId) => setPart(index, { kind: "field", campoId }),
                      "Elige un campo",
                      `Campo de la parte ${index + 1}`,
                    )}
                  </div>
                ) : (
                  <select
                    id={`${idPrefix}-part-${index}`}
                    aria-label={`Separador de la parte ${index + 1}`}
                    value={part.sep}
                    disabled={disabled}
                    onChange={(event) => setPart(index, { kind: "sep", sep: event.target.value as ConcatSeparator })}
                    className={`${inputClass} flex-1`}
                  >
                    {CONCAT_SEPARATORS.map((sep) => (
                      <option key={sep || "none"} value={sep}>
                        {SEPARATOR_LABELS[sep]}
                      </option>
                    ))}
                  </select>
                )}

                {draft.parts.length > 2 && (
                  <button
                    type="button"
                    onClick={() => removePart(index)}
                    disabled={disabled}
                    data-tooltip="Quitar esta parte"
                    aria-label={`Quitar la parte ${index + 1}`}
                    className="rounded-lg p-1.5 text-danger transition hover:bg-danger-soft disabled:opacity-50"
                  >
                    <X className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                  </button>
                )}
              </li>
            ))}
          </ol>

          {draft.parts.length < MAX_CONCAT_PARTS && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => onChange({ ...draft, parts: [...draft.parts, { kind: "field", campoId: "" }] })}
              className="inline-flex items-center gap-1.5 text-sm font-semibold text-primary underline-offset-2 hover:underline disabled:opacity-50"
            >
              <Plus className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
              Agregar parte
            </button>
          )}

          <label className="flex items-center gap-2 text-sm text-ink">
            <input
              type="checkbox"
              checked={draft.nullAsEmpty}
              disabled={disabled}
              onChange={(event) => onChange({ ...draft, nullAsEmpty: event.target.checked })}
              className="h-4 w-4 rounded border-line accent-primary"
            />
            Tratar valores vacíos como texto vacío
          </label>
        </div>
      )}

      {isArithmetic(draft.op) && (
        <div className="grid gap-4 sm:grid-cols-2">
          {operandControl("left", "Primer operando")}
          {operandControl("right", "Segundo operando")}
        </div>
      )}

      {options.length === 0 && (
        <p className="text-xs text-muted">
          Este catálogo todavía no tiene campos compatibles con esta operación. Crea primero los campos normales.
        </p>
      )}
    </div>
  );
}
