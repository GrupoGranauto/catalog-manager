"use client";

import { Filter } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import {
  DATE_TYPES,
  NUMBER_TYPES,
  distinctValues,
  isFilterActive,
  type ColumnFilter,
  type FilterableColumn,
} from "@/lib/columnFilters";

interface ColumnHeaderFilterProps {
  column: FilterableColumn;
  records: Record<string, unknown>[];
  filter: ColumnFilter | undefined;
  onApply: (filter: ColumnFilter | null) => void;
}

const POPOVER_WIDTH = 288;
const MAX_VISIBLE_VALUES = 300;

const smallInput =
  "mt-1 w-full rounded-lg border border-line bg-surface px-2 py-1 text-xs text-ink outline-none focus:border-primary focus:ring-2 focus:ring-primary/20";

export default function ColumnHeaderFilter({
  column,
  records,
  filter,
  onApply,
}: ColumnHeaderFilterProps) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState({ top: 0, left: 0 });
  const buttonRef = useRef<HTMLButtonElement>(null);

  const active = filter ? isFilterActive(filter) : false;

  function toggle() {
    if (open) {
      setOpen(false);
      return;
    }

    const rect = buttonRef.current?.getBoundingClientRect();

    if (rect) {
      setPosition({
        top: rect.bottom + 6,
        left: Math.max(
          8,
          Math.min(rect.left, window.innerWidth - POPOVER_WIDTH - 8)
        ),
      });
    }

    setOpen(true);
  }

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        onClick={toggle}
        title={active ? "Filtro activo" : "Filtrar esta columna"}
        aria-label={`Filtrar ${column.etiqueta}`}
        className={`ml-1.5 inline-flex h-5 w-5 items-center justify-center rounded align-middle transition ${
          active
            ? "bg-primary text-white"
            : "text-muted/60 hover:bg-primary/10 hover:text-primary"
        }`}
      >
        <Filter className="h-3 w-3" aria-hidden="true" />
      </button>

      {/* En un portal: la cabecera es sticky y crea su propio contexto de
          apilamiento, así el panel nunca queda tapado por otra cabecera. */}
      {open &&
        createPortal(
          <FilterPopover
            column={column}
            records={records}
            filter={filter}
            position={position}
            onClose={() => setOpen(false)}
            onApply={(next) => {
              onApply(next);
              setOpen(false);
            }}
          />,
          document.body
        )}
    </>
  );
}

interface FilterPopoverProps {
  column: FilterableColumn;
  records: Record<string, unknown>[];
  filter: ColumnFilter | undefined;
  position: { top: number; left: number };
  onClose: () => void;
  onApply: (filter: ColumnFilter | null) => void;
}

function FilterPopover({
  column,
  records,
  filter,
  position,
  onClose,
  onApply,
}: FilterPopoverProps) {
  const tipo = column.tipo.toUpperCase();
  const isDate = DATE_TYPES.includes(tipo);
  const isNumber = NUMBER_TYPES.includes(tipo);
  const isText = !isDate && !isNumber && tipo !== "BOOL";

  const panelRef = useRef<HTMLDivElement>(null);

  const options = useMemo(
    () => distinctValues(records, column.nombre_campo, tipo),
    [records, column.nombre_campo, tipo]
  );

  const [term, setTerm] = useState(filter?.value || "");
  const [from, setFrom] = useState(filter?.from || "");
  const [to, setTo] = useState(filter?.to || "");
  const [min, setMin] = useState(filter?.min || "");
  const [max, setMax] = useState(filter?.max || "");
  const [checked, setChecked] = useState<Set<string>>(
    () => new Set(filter?.values ?? options.map((o) => o.key))
  );

  // Cerrar al hacer scroll fuera del panel: el popover es "fixed" y se
  // quedaría flotando lejos de su cabecera.
  useEffect(() => {
    function handleScroll(event: Event) {
      if (panelRef.current?.contains(event.target as Node)) {
        return;
      }

      onClose();
    }

    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        onClose();
      }
    }

    window.addEventListener("scroll", handleScroll, true);
    window.addEventListener("resize", onClose);
    window.addEventListener("keydown", handleKey);

    return () => {
      window.removeEventListener("scroll", handleScroll, true);
      window.removeEventListener("resize", onClose);
      window.removeEventListener("keydown", handleKey);
    };
  }, [onClose]);

  const needle = term.trim().toLowerCase();

  // ESTATUS se ve como Activo / Baja en la tabla; aquí se nombra igual.
  const labelFor = (o: { key: string; label: string }) =>
    column.nombre_campo === "ESTATUS" && tipo === "BOOL"
      ? o.key === "true"
        ? "Activo"
        : o.key === "false"
          ? "Baja"
          : o.label
      : o.label;

  const visible = useMemo(
    () =>
      needle
        ? options.filter(
            (o) =>
              labelFor(o).toLowerCase().includes(needle) ||
              o.key.toLowerCase().includes(needle)
          )
        : options,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [options, needle]
  );

  const shown = visible.slice(0, MAX_VISIBLE_VALUES);
  const allVisibleChecked =
    visible.length > 0 && visible.every((o) => checked.has(o.key));

  function handleTermChange(value: string) {
    setTerm(value);

    // Igual que en Excel: al escribir se marcan solo las coincidencias.
    const lower = value.trim().toLowerCase();

    setChecked(
      new Set(
        (lower
          ? options.filter(
              (o) =>
                labelFor(o).toLowerCase().includes(lower) ||
                o.key.toLowerCase().includes(lower)
            )
          : options
        ).map((o) => o.key)
      )
    );
  }

  function toggleValue(key: string) {
    setChecked((current) => {
      const next = new Set(current);

      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }

      return next;
    });
  }

  function toggleAllVisible() {
    setChecked((current) => {
      const next = new Set(current);

      for (const option of visible) {
        if (allVisibleChecked) {
          next.delete(option.key);
        } else {
          next.add(option.key);
        }
      }

      return next;
    });
  }

  const hasRange = isDate ? Boolean(from || to) : isNumber ? Boolean(min || max) : false;
  const allChecked = checked.size === options.length;
  const canApply = checked.size > 0;

  function handleApply() {
    const next: ColumnFilter = { field: column.nombre_campo };

    if (isDate) {
      if (from) next.from = from;
      if (to) next.to = to;
    }

    if (isNumber) {
      if (min) next.min = min;
      if (max) next.max = max;
    }

    if (isText && term.trim()) {
      next.value = term.trim();
    }

    if (!allChecked) {
      next.values = options.filter((o) => checked.has(o.key)).map((o) => o.key);
    }

    onApply(isFilterActive(next) ? next : null);
  }

  return (
    <>
      <div className="fixed inset-0 z-40" onClick={onClose} />

      <div
        ref={panelRef}
        style={{
          top: position.top,
          left: position.left,
          width: POPOVER_WIDTH,
          maxHeight: `calc(100vh - ${position.top}px - 8px)`,
        }}
        className="fixed z-50 overflow-y-auto rounded-xl border border-line bg-surface p-3 text-left text-ink shadow-lg"
      >
        <p className="text-xs font-semibold text-ink">{column.etiqueta}</p>

        {isDate && (
          <div className="mt-2 grid grid-cols-2 gap-2">
            <label className="text-xs text-muted">
              Desde
              <input
                type="date"
                value={from}
                onChange={(event) => setFrom(event.target.value)}
                className={smallInput}
              />
            </label>

            <label className="text-xs text-muted">
              Hasta
              <input
                type="date"
                value={to}
                onChange={(event) => setTo(event.target.value)}
                className={smallInput}
              />
            </label>
          </div>
        )}

        {isNumber && (
          <div className="mt-2 grid grid-cols-2 gap-2">
            <label className="text-xs text-muted">
              Mínimo
              <input
                type="number"
                value={min}
                onChange={(event) => setMin(event.target.value)}
                className={smallInput}
              />
            </label>

            <label className="text-xs text-muted">
              Máximo
              <input
                type="number"
                value={max}
                onChange={(event) => setMax(event.target.value)}
                className={smallInput}
              />
            </label>
          </div>
        )}

        {(isText || isDate || isNumber) && (
          <input
            type="text"
            value={term}
            onChange={(event) => handleTermChange(event.target.value)}
            aria-label={`Buscar en ${column.etiqueta}`}
            placeholder={isText ? "Buscar (contiene)..." : "Buscar valor..."}
            autoFocus={isText}
            className="mt-2 w-full rounded-lg border border-line bg-surface px-2 py-1.5 text-xs text-ink outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
          />
        )}

        <div className="mt-2 max-h-52 overflow-y-auto rounded-lg border border-line p-2">
          {visible.length === 0 ? (
            <p className="text-xs text-muted">Sin coincidencias.</p>
          ) : (
            <>
              <label className="flex items-center gap-2 border-b border-line pb-1.5 text-xs font-medium text-ink">
                <input
                  type="checkbox"
                  checked={allVisibleChecked}
                  onChange={toggleAllVisible}
                  className="h-3.5 w-3.5 rounded border-line accent-primary"
                />
                {needle ? "Seleccionar resultados" : "Seleccionar todo"}
              </label>

              <div className="mt-1.5 space-y-1">
                {shown.map((option) => (
                  <label
                    key={option.key}
                    className="flex items-center gap-2 text-xs text-ink"
                  >
                    <input
                      type="checkbox"
                      checked={checked.has(option.key)}
                      onChange={() => toggleValue(option.key)}
                      className="h-3.5 w-3.5 shrink-0 rounded border-line accent-primary"
                    />

                    <span
                      className={`min-w-0 flex-1 truncate ${
                        option.key === "" ? "italic text-muted" : ""
                      }`}
                      title={labelFor(option)}
                    >
                      {labelFor(option)}
                    </span>

                    <span className="text-muted/70">{option.count}</span>
                  </label>
                ))}
              </div>

              {visible.length > shown.length && (
                <p className="mt-2 text-xs text-muted">
                  Mostrando {shown.length} de {visible.length} valores. Usa la
                  búsqueda para acotar.
                </p>
              )}
            </>
          )}
        </div>

        <div className="mt-3 flex items-center justify-between">
          <button
            type="button"
            onClick={() => onApply(null)}
            disabled={!filter && !hasRange && allChecked && !term.trim()}
            className="text-xs font-semibold text-primary underline-offset-2 hover:underline disabled:cursor-not-allowed disabled:no-underline disabled:opacity-40"
          >
            Limpiar
          </button>

          <div className="flex gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-line px-3 py-1 text-xs font-semibold text-ink hover:bg-primary-soft"
            >
              Cancelar
            </button>

            <button
              type="button"
              onClick={handleApply}
              disabled={!canApply}
              className="rounded-lg bg-primary px-3 py-1 text-xs font-semibold text-white hover:bg-primary-hover disabled:cursor-not-allowed disabled:opacity-50"
            >
              Aplicar
            </button>
          </div>
        </div>
      </div>
    </>
  );
}
