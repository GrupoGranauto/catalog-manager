import type { ReactNode } from "react";

import Pagination from "@/components/ui/Pagination";
import { rangeLabel } from "@/lib/pagination";

interface TableFooterProps {
  page: number;
  pageSize: number;
  total: number;
  // Filas mostradas en esta página.
  shown: number;
  singular: string;
  plural: string;
  onPageChange: (page: number) => void;
  // Texto propio del rango (p. ej. con filtros: «… filtrados · 120 en total»); por omisión «1–25 de 87 usuarios».
  summary?: ReactNode;
  format?: (value: number) => string;
}

// Pie de tabla (AI DS DataTable): el rango a la izquierda (anunciado con `aria-live`) y la paginación a la derecha; es el ÚNICO lugar que genera el texto del rango. Va dentro del contenedor
// de la tabla, debajo de las filas.
export default function TableFooter({
  page,
  pageSize,
  total,
  shown,
  singular,
  plural,
  onPageChange,
  summary,
  format,
}: TableFooterProps) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3 border-t border-line px-4 py-3">
      <p className="text-[13px] text-secondary" aria-live="polite">
        {summary ?? rangeLabel({ page, pageSize, total, shown, singular, plural, format })}
      </p>

      <Pagination page={page} totalPages={totalPages} onPageChange={onPageChange} />
    </div>
  );
}
