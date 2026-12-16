"use client";

import { useEffect, useId, useRef, useState } from "react";

import { inputClass } from "@/components/ui/FormField";
import ReferenceStatusBadge from "@/components/ReferenceStatusBadge";
import { authFetch } from "@/lib/authFetch";
import {
  MSG_OPTIONS_FAILED,
  optionLabel,
  optionValue,
  optionsUrl,
  referenceFailureMessage,
  type ReferenceOption,
  type ReferenceOptionsPage,
} from "@/lib/referenceFields";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const SEARCH_DELAY_MS = 300;
const PAGE_SIZE = 20;

interface ReferenceSelectProps {
  catalogId: string;
  campoId: string;
  // Nombre del control: la LLAVE viaja con este nombre en el formulario (campo oculto).
  name: string;
  id?: string;
  required?: boolean;
  disabled?: boolean;
  // Valor guardado (llave) y, si se conoce, su presentacion y estado.
  initialKey?: string;
  initialLabel?: string | null;
  initialState?: string | null;
  // Error del campo (FormField): marca el control y lo enlaza con su mensaje.
  invalid?: boolean;
  describedBy?: string;
  // Se eligio o se quito una llave (no hay evento nativo de cambio: la llave viaja en un control oculto).
  onValueChange?: () => void;
}

// Selector con busqueda de un campo REFERENCIA (combobox). Solo ofrece llaves vigentes y unicas del origen: el servidor devuelve llave y presentacion y nada mas. Muestra el nombre antes que la llave
// y busca por ambos. Cada busqueda es una consulta: se espera a que deje de teclear.
export default function ReferenceSelect({ catalogId, campoId, name, id, required, disabled, initialKey = "", initialLabel = null, initialState = null, invalid = false, describedBy, onValueChange }: ReferenceSelectProps) {
  const baseId = useId();
  const controlId = id ?? `${baseId}-control`;
  const listId = `${baseId}-list`;

  const [selected, setSelected] = useState<{ key: string; label: string | null }>({ key: initialKey, label: initialLabel });
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<ReferenceOption[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(-1);
  const requestId = useRef(0);
  const box = useRef<HTMLDivElement>(null);

  async function load(query: string, cursor: string | null) {
    const mine = ++requestId.current;

    setLoading(true);
    setError(null);

    try {
      const response = await authFetch(optionsUrl(API_URL, catalogId, campoId, { q: query, cursor, limit: PAGE_SIZE }));
      const body = await response.json().catch(() => null);

      if (mine !== requestId.current) {
        return;
      }

      if (!response.ok) {
        throw new Error(referenceFailureMessage(body, MSG_OPTIONS_FAILED));
      }

      const page = body as ReferenceOptionsPage;

      setOptions((current) => (cursor ? [...current, ...page.data] : page.data));
      setNext(page.siguiente ?? null);
      setActive(-1);
    } catch (failure) {
      if (mine === requestId.current) {
        setError(failure instanceof Error ? failure.message : MSG_OPTIONS_FAILED);
      }
    } finally {
      if (mine === requestId.current) {
        setLoading(false);
      }
    }
  }

  // Busqueda con espera: nada se consulta mientras la lista esta cerrada.
  useEffect(() => {
    if (!open) {
      return;
    }

    const timer = setTimeout(() => void load(text, null), text === "" ? 0 : SEARCH_DELAY_MS);

    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, text, catalogId, campoId]);

  useEffect(() => {
    function onPointerDown(event: PointerEvent) {
      if (box.current && !box.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }

    document.addEventListener("pointerdown", onPointerDown);

    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, []);

  function choose(option: ReferenceOption) {
    setSelected({ key: optionValue(option), label: option.presentacion });
    setText("");
    setOpen(false);
    onValueChange?.();
  }

  function clear() {
    setSelected({ key: "", label: null });
    setText("");
    onValueChange?.();
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setOpen(true);
      setActive((index) => Math.min(index + 1, options.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((index) => Math.max(index - 1, 0));
    } else if (event.key === "Enter" && open && active >= 0 && options[active]) {
      event.preventDefault();
      choose(options[active]);
    } else if (event.key === "Escape" && open) {
      // Cierra solo la lista: el dialogo que la contiene no debe recibir este Escape.
      event.preventDefault();
      event.stopPropagation();
      event.nativeEvent.stopImmediatePropagation();
      setOpen(false);
    }
  }

  const summary = selected.key === "" ? "" : selected.label ? `${selected.label} · ${selected.key}` : selected.key;

  return (
    <div ref={box} className="relative" data-reference-select>
      {/* La llave viaja en el formulario con el nombre del campo. */}
      <input type="hidden" name={name} value={selected.key} />

      <div className="flex items-center gap-2">
        <input
          id={controlId}
          type="text"
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={active >= 0 ? `${listId}-${active}` : undefined}
          aria-required={required || undefined}
          aria-invalid={invalid || undefined}
          aria-describedby={describedBy}
          autoComplete="off"
          disabled={disabled}
          value={open ? text : summary}
          placeholder={open ? "Buscar por nombre o llave" : "Seleccionar"}
          onFocus={() => setOpen(true)}
          onChange={(event) => {
            setText(event.target.value);
            setOpen(true);
          }}
          onKeyDown={onKeyDown}
          className={inputClass}
        />

        {selected.key !== "" && !required && !disabled && (
          <button type="button" onClick={clear} className="shrink-0 text-xs font-medium text-primary hover:underline">
            Quitar
          </button>
        )}
      </div>

      {initialState && initialState !== "OK" && selected.key === initialKey && selected.key !== "" && (
        <p className="mt-2">
          <ReferenceStatusBadge state={initialState} />
        </p>
      )}

      {open && (
        <ul id={listId} role="listbox" className="absolute z-20 mt-1 max-h-64 w-full overflow-auto rounded-md border border-line-strong bg-surface py-1 text-sm shadow-lg">
          {options.map((option, index) => (
            <li
              key={`${optionValue(option)}-${index}`}
              id={`${listId}-${index}`}
              role="option"
              aria-selected={optionValue(option) === selected.key}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(option)}
              className={`cursor-pointer px-3 py-2 ${index === active ? "bg-hover" : ""} ${optionValue(option) === selected.key ? "font-medium text-primary" : "text-ink"}`}
            >
              {optionLabel(option)}
            </li>
          ))}

          {loading && <li className="px-3 py-2 text-muted" role="status">Buscando…</li>}
          {!loading && error && <li className="px-3 py-2 text-danger" role="alert">{error}</li>}
          {!loading && !error && options.length === 0 && <li className="px-3 py-2 text-muted">Sin coincidencias.</li>}

          {!loading && next && (
            <li className="px-3 py-1">
              <button type="button" onMouseDown={(event) => event.preventDefault()} onClick={() => void load(text, next)} className="text-xs font-medium text-primary hover:underline">
                Cargar más
              </button>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
