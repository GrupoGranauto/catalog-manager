"use client";

import { X } from "lucide-react";
import type { ReactNode } from "react";

import SearchInput from "@/components/ui/SearchInput";

export interface FilterChip {
  // Clave estable del filtro (p. ej. el nombre del campo).
  id: string;
  // Texto visible y base del nombre accesible: «Estado: 2», «Desde: 2026-01-01».
  label: string;
  onRemove: () => void;
}

interface FilterBarProps {
  ariaLabel: string;
  // Búsqueda (opcional). El valor y el cambio los controla el consumidor (su debounce, si lo tiene, no cambia).
  search?: {
    value: string;
    onChange: (value: string) => void;
    placeholder: string;
    label: string;
  };
  // Filtros rápidos (selectores, segmentados, fechas…): los pone el consumidor.
  filters?: ReactNode;
  // Resumen de resultados («8 de 11 organizaciones»): visible y anunciado (`aria-live="polite"`).
  summary?: ReactNode;
  // Acciones auxiliares de la barra (no la acción principal de la página, que va en el PageHeader).
  actions?: ReactNode;
  // Filtros activos: un chip por filtro, cada uno con su botón «Quitar filtro …», más «Limpiar filtros».
  chips?: FilterChip[];
  onClearAll?: () => void;
  className?: string;
}

// Barra de filtros compartida (AI DS FilterBar): búsqueda → filtros rápidos → resumen/acciones, y debajo la fila de chips de filtros activos con «Limpiar filtros». Solo presentación: la lógica de filtrado
// sigue en cada pantalla.
export default function FilterBar({
  ariaLabel,
  search,
  filters,
  summary,
  actions,
  chips = [],
  onClearAll,
  className = "",
}: FilterBarProps) {
  return (
    <div className={`space-y-3 ${className}`.trim()}>
      <div role="search" aria-label={ariaLabel} className="flex flex-wrap items-center gap-x-3 gap-y-3">
        {search && (
          <SearchInput
            value={search.value}
            onChange={(event) => search.onChange(event.target.value)}
            onClear={() => search.onChange("")}
            placeholder={search.placeholder}
            aria-label={search.label}
            className="min-w-0 flex-1 basis-56"
          />
        )}

        {filters && <div className="flex flex-wrap items-center gap-3">{filters}</div>}

        {(summary || actions) && (
          <div className="ml-auto flex flex-wrap items-center gap-x-4 gap-y-2">
            {summary && (
              <p className="text-sm text-muted" aria-live="polite">
                {summary}
              </p>
            )}

            {actions}
          </div>
        )}
      </div>

      {chips.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <ul aria-label="Filtros activos" className="flex flex-wrap items-center gap-2">
            {chips.map((chip) => (
              <li
                key={chip.id}
                className="inline-flex h-7 items-center gap-1 rounded-full bg-primary-soft pl-3 pr-1 text-[13px] font-medium text-primary"
              >
                <span>{chip.label}</span>

                <button
                  type="button"
                  onClick={chip.onRemove}
                  aria-label={`Quitar filtro ${chip.label}`}
                  className="inline-flex h-5 w-5 items-center justify-center rounded-full transition-colors duration-100 hover:bg-primary-soft-border"
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>

          {onClearAll && (
            <button
              type="button"
              onClick={onClearAll}
              className="text-sm font-medium text-primary underline-offset-2 hover:underline"
            >
              Limpiar filtros
            </button>
          )}
        </div>
      )}
    </div>
  );
}
