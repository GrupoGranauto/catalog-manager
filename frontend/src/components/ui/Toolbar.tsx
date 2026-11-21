import type { ReactNode } from "react";

interface ToolbarProps {
  // Izquierda: búsqueda y filtros (crece y se parte en varias líneas si hace falta).
  start?: ReactNode;
  // Derecha: exportar, crear y otras acciones; en pantallas angostas pasan debajo.
  end?: ReactNode;
  className?: string;
  ariaLabel?: string;
}

// Barra de herramientas estándar sobre una tabla o lista: lo que filtra a la izquierda, lo que actúa a la derecha. Sin desbordes en móvil (todo se parte en líneas).
export default function Toolbar({ start, end, className = "", ariaLabel }: ToolbarProps) {
  return (
    <div role="toolbar" aria-label={ariaLabel} className={`flex flex-wrap items-center justify-between gap-x-4 gap-y-3 ${className}`.trim()}>
      <div className="flex min-w-0 flex-1 basis-72 flex-wrap items-center gap-3">{start}</div>

      {end && <div className="flex flex-wrap items-center gap-2">{end}</div>}
    </div>
  );
}
