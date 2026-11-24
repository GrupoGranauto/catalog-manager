import { ChevronLeft, ChevronRight } from "lucide-react";

import { pageItems } from "@/lib/pagination";

interface PaginationProps {
  page: number;
  totalPages: number;
  onPageChange: (page: number) => void;
}

const buttonBase =
  "inline-flex h-8 min-w-8 items-center justify-center rounded-md px-2 text-[13px] font-medium tabular-nums transition-colors duration-100 disabled:cursor-not-allowed disabled:text-muted disabled:opacity-60";

// Paginación (AI DS Pagination): Anterior, hasta 7 números con «…» y Siguiente; página actual relleno `primary` con `aria-current`. En < 768 px solo Anterior · «Página n de N» · Siguiente (sin
// desbordes). El selector de filas NO existe: ningún listado admite hoy un tamaño de página configurable (NO IMPLEMENTADO — SIN SOPORTE FUNCIONAL).
export default function Pagination({
  page,
  totalPages,
  onPageChange,
}: PaginationProps) {
  if (totalPages <= 1) {
    return null;
  }

  return (
    <nav aria-label="Paginación" className="flex items-center gap-1">
      <button
        type="button"
        onClick={() => onPageChange(page - 1)}
        disabled={page <= 1}
        aria-label="Página anterior"
        className={`${buttonBase} text-secondary hover:bg-hover`}
      >
        <ChevronLeft className="h-4 w-4" aria-hidden="true" />
      </button>

      <span className="px-2 text-[13px] text-secondary tabular-nums md:hidden" aria-live="polite">
        Página {page} de {totalPages}
      </span>

      <ul className="hidden items-center gap-1 md:flex">
        {pageItems(page, totalPages).map((item, index) => (
          <li key={item === "gap" ? `gap-${index}` : item}>
            {item === "gap" ? (
              <span className="px-1 text-muted" aria-hidden="true">
                …
              </span>
            ) : (
              <button
                type="button"
                onClick={() => onPageChange(item)}
                aria-current={item === page ? "page" : undefined}
                aria-label={`Página ${item}`}
                className={`${buttonBase} ${
                  item === page
                    ? "bg-primary text-on-primary"
                    : "text-secondary hover:bg-hover"
                }`}
              >
                {item}
              </button>
            )}
          </li>
        ))}
      </ul>

      <button
        type="button"
        onClick={() => onPageChange(page + 1)}
        disabled={page >= totalPages}
        aria-label="Página siguiente"
        className={`${buttonBase} text-secondary hover:bg-hover`}
      >
        <ChevronRight className="h-4 w-4" aria-hidden="true" />
      </button>
    </nav>
  );
}
