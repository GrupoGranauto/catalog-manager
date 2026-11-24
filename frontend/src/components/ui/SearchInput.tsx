"use client";

import { Search, X } from "lucide-react";
import type { InputHTMLAttributes } from "react";

// Búsqueda (AI DS FilterBar/Input): icono Lucide a la izquierda, 40 px de alto, hasta 360 px de ancho, foco visible global y, con texto, botón para LIMPIAR (si el consumidor pasa `onClear`).
// La lógica de búsqueda (y su debounce, donde ya existe) sigue siendo del consumidor.
export default function SearchInput({
  className = "",
  inputClassName = "",
  onClear,
  clearLabel = "Limpiar búsqueda",
  ...rest
}: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & {
  // Clases extra del <input> (p. ej. una altura común en una barra de filtros).
  inputClassName?: string;
  // Muestra el botón de limpiar cuando hay texto.
  onClear?: () => void;
  clearLabel?: string;
}) {
  const hasValue = typeof rest.value === "string" ? rest.value !== "" : false;
  const showClear = Boolean(onClear) && hasValue;

  return (
    <div className={`relative w-full max-w-90 ${className}`}>
      <Search
        className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted"
        aria-hidden="true"
      />

      <input
        type="search"
        className={`min-h-10 w-full rounded-md border border-line-strong bg-surface py-2 pl-9 text-sm text-ink placeholder:text-muted transition-colors duration-100 hover:border-muted focus:border-primary [&::-webkit-search-cancel-button]:hidden [&::-webkit-search-decoration]:hidden ${
          showClear ? "pr-9" : "pr-3"
        } ${inputClassName}`}
        {...rest}
      />

      {showClear && (
        <button
          type="button"
          onClick={onClear}
          aria-label={clearLabel}
          className="absolute right-1.5 top-1/2 inline-flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded text-muted transition-colors duration-100 hover:bg-hover hover:text-ink"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      )}
    </div>
  );
}
