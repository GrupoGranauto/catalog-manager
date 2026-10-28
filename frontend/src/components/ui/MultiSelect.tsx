"use client";

import { Check, ChevronDown, Search, X } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import { handleOptionKeyDown, handleSearchKeyDown } from "@/lib/multiSelectKeys";

export interface MultiSelectOption {
  value: string;
  label: string;
}

// Multiseleccion con chips (no el selector nativo multiple): lista desplegable con buscador, opciones marcables y chips quitables. Una opcion no se puede elegir dos veces.
// Teclado: Tab recorre; Enter/Espacio abren y marcan; Escape cierra la lista (sin cerrar el dialogo que la contiene).
export default function MultiSelect({
  id,
  options,
  selected,
  onToggle,
  placeholder,
  noun,
  nounPlural,
  invalid = false,
  searchFrom = 6,
  disabled = false,
}: {
  id: string;
  options: MultiSelectOption[];
  selected: string[];
  // Se avisa de UN valor a alternar (no de la lista completa): el padre actualiza su estado de forma funcional y varios clics seguidos no pisan al anterior.
  onToggle: (value: string) => void;
  placeholder: string;
  // Para los textos accesibles: «Quitar Granauto».
  noun?: string;
  nounPlural?: string;
  invalid?: boolean;
  // Con tantas opciones o mas se muestra el buscador.
  searchFrom?: number;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const listId = useId();

  useEffect(() => {
    if (!open) {
      return;
    }

    function handlePointer(event: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }

    document.addEventListener("mousedown", handlePointer);

    return () => document.removeEventListener("mousedown", handlePointer);
  }, [open]);

  const chosen = selected
    .map((value) => options.find((option) => option.value === value))
    .filter((option): option is MultiSelectOption => option !== undefined);

  const term = query.trim().toLowerCase();
  const visible = term ? options.filter((option) => option.label.toLowerCase().includes(term)) : options;

  function handleContainerKey(event: KeyboardEvent) {
    if (event.key === "Escape" && open) {
      event.preventDefault();
      event.stopPropagation();
      event.nativeEvent.stopImmediatePropagation();
      setOpen(false);
      setQuery("");
      triggerRef.current?.focus();
    }
  }

  return (
    <div ref={rootRef} onKeyDown={handleContainerKey} className="space-y-2">
      {chosen.length > 0 && (
        <ul aria-label="Seleccionadas" className="flex flex-wrap gap-2">
          {chosen.map((option) => (
            <li key={option.value} className="inline-flex max-w-full items-center gap-1 rounded-full bg-primary-soft py-1 pl-3 pr-1 text-sm font-medium text-primary">
              <span className="truncate">{option.label}</span>

              <button
                type="button"
                disabled={disabled}
                onClick={() => onToggle(option.value)}
                aria-label={`Quitar ${option.label}`}
                className="rounded-full p-0.5 transition hover:bg-primary/15 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}

      <button
        ref={triggerRef}
        id={id}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen((value) => !value)}
        className={`flex w-full items-center min-h-10 justify-between gap-2 rounded-md border bg-surface px-3 py-2 text-left text-sm text-ink outline-none transition-colors duration-100 hover:border-muted focus:border-primary focus:ring-1 focus:ring-primary disabled:cursor-not-allowed disabled:opacity-60 ${
          invalid ? "border-danger" : "border-line-strong"
        }`}
      >
        <span className={chosen.length === 0 ? "text-muted" : ""}>
          {chosen.length === 0 ? placeholder : `${chosen.length} ${chosen.length === 1 ? (noun ?? "seleccionada") : (nounPlural ?? "seleccionadas")}`}
        </span>

        <ChevronDown className={`h-4 w-4 shrink-0 text-muted transition-transform ${open ? "rotate-180" : ""}`} aria-hidden="true" />
      </button>

      {open && (
        <div className="rounded-lg border border-line bg-surface p-2">
          {options.length >= searchFrom && (
            <div className="relative mb-2">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" aria-hidden="true" />

              <input
                type="text"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={handleSearchKeyDown}
                placeholder="Buscar…"
                aria-label="Buscar en la lista"
                autoComplete="off"
                className="w-full rounded-md border border-line-strong bg-surface py-1.5 pl-9 pr-3 text-sm text-ink placeholder:text-muted outline-none focus:border-primary focus:ring-1 focus:ring-primary"
              />
            </div>
          )}

          <ul id={listId} role="listbox" aria-multiselectable="true" className="max-h-48 space-y-0.5 overflow-y-auto">
            {visible.length === 0 ? (
              <li className="px-2 py-2 text-sm text-muted">Sin resultados.</li>
            ) : (
              visible.map((option) => {
                const isSelected = selected.includes(option.value);

                return (
                  <li
                    key={option.value}
                    role="option"
                    aria-selected={isSelected}
                    tabIndex={0}
                    onClick={() => onToggle(option.value)}
                    onKeyDown={(event) => handleOptionKeyDown(event, () => onToggle(option.value))}
                    className={`flex cursor-pointer items-center justify-between gap-2 rounded-md px-2 py-1.5 text-sm transition hover:bg-hover ${
                      isSelected ? "bg-primary-soft font-medium text-primary" : "text-ink"
                    }`}
                  >
                    <span className="truncate">{option.label}</span>
                    {isSelected && <Check className="h-4 w-4 shrink-0" aria-hidden="true" />}
                  </li>
                );
              })
            )}
          </ul>
        </div>
      )}
    </div>
  );
}
