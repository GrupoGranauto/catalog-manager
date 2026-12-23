import { ChevronDown, ChevronUp } from "lucide-react";

import { canMove, type MoveDirection } from "@/lib/fieldOrder";

interface MoveButtonsProps {
  // Identificador del elemento (para devolver el foco al mismo boton tras mover; ver useListReorder).
  id: string | number;
  // Nombre legible del elemento (lo anuncia el lector de pantalla).
  label: string;
  index: number;
  total: number;
  disabled?: boolean;
  onMove: (id: string | number, direction: MoveDirection) => void;
}

const BUTTON =
  "inline-flex h-8 w-8 items-center justify-center rounded-lg text-secondary transition-colors duration-100 hover:bg-hover hover:text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary disabled:cursor-not-allowed disabled:opacity-40";

// Alternativa accesible al arrastre: subir y bajar un elemento con botones (teclado, lector de pantalla y tactil). Un boton queda deshabilitado en el borde de la lista.
export default function MoveButtons({ id, label, index, total, disabled = false, onMove }: MoveButtonsProps) {
  return (
    <span className="flex shrink-0 items-center">
      <button
        type="button"
        data-move-id={String(id)}
        data-move-dir="-1"
        disabled={disabled || !canMove(total, index, -1)}
        onClick={() => onMove(id, -1)}
        data-tooltip="Subir"
        aria-label={`Mover ${label} arriba`}
        className={BUTTON}
      >
        <ChevronUp className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
      </button>

      <button
        type="button"
        data-move-id={String(id)}
        data-move-dir="1"
        disabled={disabled || !canMove(total, index, 1)}
        onClick={() => onMove(id, 1)}
        data-tooltip="Bajar"
        aria-label={`Mover ${label} abajo`}
        className={BUTTON}
      >
        <ChevronDown className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
      </button>
    </span>
  );
}
