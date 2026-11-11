import { Check, Circle } from "lucide-react";

import { evaluateRequirements, type RequirementField } from "@/lib/objectiveRequirements";

interface ObjectiveRequirementsStatusProps {
  // Campos persistidos (o persistidos + borradores del constructor, ver `withDrafts`). Cuenta solo lo que cuenta en el backend: normales, activos, Texto / Fecha / Decimal.
  fields: readonly RequirementField[];
  className?: string;
}

// Cumplimiento de los campos minimos de un catalogo de OBJETIVOS: Texto, Fecha y Decimal (STRING, DATE, NUMERIC). Es una guia para quien configura, no un bloqueo: un catalogo incompleto se
// puede seguir editando; el backend es la autoridad y solo impide crear o actualizar la tabla mientras falte alguno. Se entiende sin color: icono, texto y estado escrito de cada requisito.
export default function ObjectiveRequirementsStatus({ fields, className = "" }: ObjectiveRequirementsStatusProps) {
  const result = evaluateRequirements(fields);

  return (
    <section aria-label="Campos mínimos de objetivos" aria-live="polite" data-objective-requirements className={`rounded-lg border border-line bg-surface p-4 ${className}`.trim()}>
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <h2 className="text-sm font-semibold text-ink">Campos mínimos de objetivos</h2>

        <p className={`text-xs font-medium ${result.isValid ? "text-success" : "text-warning"}`}>
          {result.isValid ? "Estructura mínima completa" : `Falta: ${result.items.filter((item) => !item.met).map((item) => item.label).join(", ")}`}
        </p>
      </div>

      <ul className="mt-3 flex flex-wrap gap-x-5 gap-y-2">
        {result.items.map((item) => (
          <li key={item.type} data-requirement={item.type} data-met={item.met} className="inline-flex items-center gap-1.5 text-sm text-ink">
            {item.met ? (
              <Check className="h-4 w-4 text-success" strokeWidth={1.75} aria-hidden="true" />
            ) : (
              <Circle className="h-4 w-4 text-muted" strokeWidth={1.75} aria-hidden="true" />
            )}

            <span className={item.met ? "" : "text-secondary"}>{item.label}</span>

            <span className="text-xs text-muted">{item.met ? "· listo" : "· falta"}</span>
          </li>
        ))}
      </ul>

      {!result.isValid && <p className="mt-2 text-xs text-muted">Puedes seguir configurando; la tabla física se podrá crear cuando estén los tres.</p>}
    </section>
  );
}
