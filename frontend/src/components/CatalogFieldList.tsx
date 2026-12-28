import { CircleAlert, GripVertical, Plus, X } from "lucide-react";

import Card from "@/components/ui/Card";
import MoveButtons from "@/components/ui/MoveButtons";
import { btnSecondary } from "@/components/ui/buttons";
import type { CalculableField } from "@/lib/calculatedFields";
import { canRemoveRow, rowSummary, type FieldRow } from "@/lib/fieldBuilder";
import type { MoveDirection } from "@/lib/fieldOrder";

interface CatalogFieldListProps {
  rows: readonly FieldRow[];
  // Campos para mostrar el tipo resultante de un campo calculado (los del catalogo y los normales del lote).
  fields: readonly CalculableField[];
  selectedId: number;
  onSelect: (id: number) => void;
  onAdd: () => void;
  onRemove: (id: number) => void;
  // Reordenamiento LOCAL de los borradores (el orden de la lista es el orden de creacion): el gesto (arrastre y botones) lo gestiona quien contiene la lista con `useListReorder`.
  // Sin esto no hay controles de orden.
  reorder?: {
    dragId: number | null;
    overId: number | null;
    move: (id: number, direction: MoveDirection) => void;
    dragProps: (id: number) => Record<string, unknown>;
  };
  // Guardado en curso: nada de la lista cambia mientras tanto.
  disabled?: boolean;
  // Motivo por el que no se pueden agregar mas campos a la lista (un campo de referencia se crea solo).
  addBlockedReason?: string;
  // Campos con algo que revisar (datos por completar, nombre invalido, reservado o repetido): se marcan en la lista aunque no sean el seleccionado.
  invalidIds?: readonly number[];
}

const DROP_BELOW = "shadow-[inset_0_-2px_0_0_var(--color-primary)]";
const DROP_ABOVE = "shadow-[inset_0_2px_0_0_var(--color-primary)]";

const STATUS_TEXT: Partial<Record<FieldRow["status"], string>> = { saving: "Guardando...", done: "Creado" };

// Panel izquierdo: los campos configurados (todavia sin guardar o ya creados). Seleccionar un campo no cambia ningun dato. El orden de la lista es el orden en que se crean: se cambia
// arrastrando (asa a la izquierda) o con los botones de subir y bajar (la alternativa accesible por teclado). Mover solo cambia el estado local.
export default function CatalogFieldList({
  rows,
  fields,
  selectedId,
  onSelect,
  onAdd,
  onRemove,
  reorder,
  disabled = false,
  addBlockedReason,
  invalidIds = [],
}: CatalogFieldListProps) {
  const reorderable = reorder !== undefined;
  const dragId = reorder?.dragId ?? null;
  const overId = reorder?.overId ?? null;
  // Con un campo ya creado en el servidor o con el guardado en curso, el orden no se puede cambiar.
  const orderLocked = disabled || rows.some((row) => row.status === "done");

  return (
    <Card padded={false} className="overflow-hidden">
      <div className="border-b border-line px-4 py-3">
        <h2 className="text-base font-semibold text-ink">Campos a crear ({rows.length})</h2>

        {reorderable && rows.length > 1 && <p className="mt-1 text-xs text-muted">Se crean en este orden. Arrastra un campo o usa las flechas para cambiarlo.</p>}
      </div>

      <ul className="divide-y divide-line">
        {rows.map((row, index) => {
          const summary = rowSummary(row, fields);
          const selected = row.id === selectedId;
          const status = STATUS_TEXT[row.status];
          const dragging = dragId === row.id;
          const over = overId === row.id && dragId !== null && dragId !== row.id;
          // Linea de destino: debajo de la fila si se arrastra hacia abajo, encima si hacia arriba.
          const dragIndex = rows.findIndex((item) => item.id === dragId);
          const drop = over ? (dragIndex < index ? DROP_BELOW : DROP_ABOVE) : "";

          return (
            <li
              key={row.id}
              data-row-id={row.id}
              {...(reorder ? reorder.dragProps(row.id) : {})}
              className={`flex items-stretch ${selected ? "bg-primary-soft" : ""} transition-colors duration-100 ${dragging ? "opacity-50" : ""} ${drop}`}
            >
              {reorderable && (
                <span
                  className={`flex w-6 shrink-0 items-center justify-center text-muted ${disabled ? "" : "cursor-grab"}`}
                  title="Arrastra para reordenar"
                  aria-hidden="true"
                  data-drag-handle="true"
                >
                  <GripVertical className="h-4 w-4" strokeWidth={1.75} />
                </span>
              )}

              <button
                type="button"
                onClick={() => onSelect(row.id)}
                aria-current={selected ? "true" : undefined}
                className="flex min-w-0 flex-1 items-center gap-2 px-3 py-3 text-left transition-colors duration-100 hover:bg-hover"
              >
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-ink">
                    {reorderable && <span className="mr-1.5 text-xs font-normal text-muted">{index + 1}.</span>}
                    {summary.title}
                  </span>
                  <span className="block truncate text-xs text-muted">
                    {summary.typeShort} · {summary.kindLabel}
                    {row.kind === "normal" && row.obligatorio ? " · Obligatorio" : ""}
                  </span>
                </span>

                {row.status === "error" ? (
                  <span className="flex shrink-0 items-center gap-1 text-xs font-medium text-danger">
                    <CircleAlert className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                    Error
                  </span>
                ) : (
                  invalidIds.includes(row.id) && (
                    <span className="flex shrink-0 items-center gap-1 text-xs font-medium text-danger">
                      <CircleAlert className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                      Revisar
                    </span>
                  )
                )}

                {status && <span className={`shrink-0 text-xs font-medium ${row.status === "done" ? "text-success" : "text-muted"}`}>{status}</span>}
              </button>

              {reorderable && rows.length > 1 && (
                <MoveButtons
                  id={row.id}
                  label={summary.title}
                  index={index}
                  total={rows.length}
                  disabled={orderLocked}
                  onMove={(id, direction) => reorder?.move(id as number, direction)}
                />
              )}

              {canRemoveRow(rows, row.id) && (
                <button
                  type="button"
                  onClick={() => onRemove(row.id)}
                  disabled={disabled}
                  data-tooltip="Quitar este campo de la lista"
                  aria-label={`Quitar ${summary.title} de la lista`}
                  className="px-3 text-danger transition-colors duration-100 hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <X className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                </button>
              )}
            </li>
          );
        })}
      </ul>

      <div className="border-t border-line p-3">
        <button type="button" onClick={onAdd} disabled={disabled || addBlockedReason !== undefined} className={`${btnSecondary} w-full`}>
          <Plus className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
          Agregar campo
        </button>
        {addBlockedReason && <p className="mt-2 text-xs text-muted">{addBlockedReason}</p>}
      </div>
    </Card>
  );
}
