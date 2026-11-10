import { CircleAlert, Plus, X } from "lucide-react";

import Card from "@/components/ui/Card";
import { btnSecondary } from "@/components/ui/buttons";
import type { CalculableField } from "@/lib/calculatedFields";
import { canRemoveRow, rowSummary, type FieldRow } from "@/lib/fieldBuilder";

interface CatalogFieldListProps {
  rows: readonly FieldRow[];
  // Campos ya creados del catalogo (para mostrar el tipo resultante de un campo calculado).
  fields: readonly CalculableField[];
  selectedId: number;
  onSelect: (id: number) => void;
  onAdd: () => void;
  onRemove: (id: number) => void;
  // Guardado en curso: nada de la lista cambia mientras tanto.
  disabled?: boolean;
  // Campos con algo que revisar (datos por completar, nombre invalido, reservado o repetido): se marcan en la lista aunque no sean el seleccionado.
  invalidIds?: readonly number[];
}

const STATUS_TEXT: Partial<Record<FieldRow["status"], string>> = { saving: "Guardando...", done: "Creado" };

// Panel izquierdo: los campos configurados (todavia sin guardar o ya creados). Seleccionar un campo no cambia ningun dato. Sin asa de arrastre mientras el reordenamiento no exista: no debe parecer que funciona.
export default function CatalogFieldList({ rows, fields, selectedId, onSelect, onAdd, onRemove, disabled = false, invalidIds = [] }: CatalogFieldListProps) {
  return (
    <Card padded={false} className="overflow-hidden">
      <div className="border-b border-line px-4 py-3">
        <h2 className="text-base font-semibold text-ink">Campos a crear ({rows.length})</h2>
      </div>

      <ul className="divide-y divide-line">
        {rows.map((row) => {
          const summary = rowSummary(row, fields);
          const selected = row.id === selectedId;
          const status = STATUS_TEXT[row.status];

          return (
            <li key={row.id} className={`flex items-stretch ${selected ? "bg-primary-soft" : ""}`}>
              <button
                type="button"
                onClick={() => onSelect(row.id)}
                aria-current={selected ? "true" : undefined}
                className="flex min-w-0 flex-1 items-center gap-2 px-3 py-3 text-left transition-colors duration-100 hover:bg-hover"
              >
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-ink">{summary.title}</span>
                  <span className="block truncate text-xs text-muted">
                    {summary.typeShort} · {summary.kindLabel}
                    {row.kind === "normal" && row.obligatorio ? " · Obligatorio" : ""}
                  </span>
                </span>

                {row.status === "error" ? (
                  <span className="flex shrink-0 items-center gap-1 text-xs font-medium text-danger">
                    <CircleAlert className="h-3.5 w-3.5" aria-hidden="true" />
                    Error
                  </span>
                ) : (
                  invalidIds.includes(row.id) && (
                    <span className="flex shrink-0 items-center gap-1 text-xs font-medium text-danger">
                      <CircleAlert className="h-3.5 w-3.5" aria-hidden="true" />
                      Revisar
                    </span>
                  )
                )}

                {status && <span className={`shrink-0 text-xs font-medium ${row.status === "done" ? "text-success" : "text-muted"}`}>{status}</span>}
              </button>

              {canRemoveRow(rows, row.id) && (
                <button
                  type="button"
                  onClick={() => onRemove(row.id)}
                  disabled={disabled}
                  title="Quitar este campo de la lista"
                  aria-label={`Quitar ${summary.title} de la lista`}
                  className="px-3 text-danger transition-colors duration-100 hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </button>
              )}
            </li>
          );
        })}
      </ul>

      <div className="border-t border-line p-3">
        <button type="button" onClick={onAdd} disabled={disabled} className={`${btnSecondary} w-full`}>
          <Plus className="h-4 w-4" aria-hidden="true" />
          Agregar campo
        </button>
      </div>
    </Card>
  );
}
