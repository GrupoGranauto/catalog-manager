"use client";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import { Filter } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { authFetch } from "@/lib/authFetch";
import {
  DATE_TYPES,
  MAX_FILTER_VALUES,
  NUMBER_TYPES,
  isFilterActive,
  toDistinctValues,
  type ColumnFilter,
  type DistinctValue,
  type FilterableColumn,
} from "@/lib/columnFilters";
import type { DistinctValuesResponse } from "@/services/records";
import { fieldFunction } from "@/lib/fieldFunction";
import { userDetail } from "@/lib/friendlyMessages";

interface ColumnHeaderFilterProps {
  column: FilterableColumn;
  catalogId: string;
  filter: ColumnFilter | undefined;
  onApply: (filter: ColumnFilter | null) => void;
  // «Conservar bajas»: estado de la lista, para que los valores y conteos del filtro salgan de las mismas filas (null = por omision).
  estado?: string | null;
  // Historico: alcance de la lista (bajas o todas las versiones) para que los valores salgan de las mismas filas.
  vigencia?: string | null;
  // Orden de la lista por esta columna (null = no ordena por ella) y como cambiarlo.
  sort?: SortDirection | null;
  onSort?: (direction: SortDirection | null) => void;
}

export type SortDirection = "asc" | "desc";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

const POPOVER_WIDTH = 288;
const MAX_VISIBLE_VALUES = 300;

const smallInput =
  "mt-1 w-full rounded-lg border border-line bg-surface px-2 py-1 text-xs text-ink outline-none focus:border-primary focus:ring-2 focus:ring-primary/20";

export default function ColumnHeaderFilter({
  column,
  catalogId,
  filter,
  onApply,
  estado = null,
  vigencia = null,
  sort = null,
  onSort,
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
        data-tooltip={active ? "Filtro activo" : sort ? "Lista ordenada por esta columna" : "Filtrar u ordenar esta columna"}
        aria-label={active ? `Filtrar ${column.etiqueta} (filtro activo)` : `Filtrar ${column.etiqueta}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        className={`ml-1.5 inline-flex h-6 w-6 items-center justify-center rounded align-middle transition ${
          active || sort
            ? "bg-primary text-on-primary"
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
            estado={estado}
            vigencia={vigencia}
            column={column}
            catalogId={catalogId}
            filter={filter}
            position={position}
            sort={sort}
            onSort={onSort && ((direction) => {
              onSort(direction);
              setOpen(false);
            })}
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
  catalogId: string;
  filter: ColumnFilter | undefined;
  position: { top: number; left: number };
  onClose: () => void;
  onApply: (filter: ColumnFilter | null) => void;
  estado: string | null;
  vigencia: string | null;
  sort: SortDirection | null;
  onSort: ((direction: SortDirection | null) => void) | undefined;
}

function sortLabel(direction: SortDirection, isDate: boolean, isNumber: boolean): string {
  if (isDate) return direction === "asc" ? "Antiguas primero" : "Recientes primero";
  if (isNumber) return direction === "asc" ? "Menor a mayor" : "Mayor a menor";

  return direction === "asc" ? "A → Z" : "Z → A";
}

function FilterPopover({
  column,
  catalogId,
  filter,
  position,
  onClose,
  onApply,
  estado,
  vigencia,
  sort,
  onSort,
}: FilterPopoverProps) {
  // Un campo REFERENCIA se filtra por su presentacion, que es texto aunque la llave sea un entero.
  const reference = column.es_referencia === true;
  const tipo = reference ? "STRING" : column.tipo.toUpperCase();
  const isDate = DATE_TYPES.includes(tipo);
  const isNumber = NUMBER_TYPES.includes(tipo);
  const isText = !isDate && !isNumber && tipo !== "BOOL";

  const panelRef = useRef<HTMLDivElement>(null);

  // Los valores distintos los calcula el servidor (A-09): el navegador ya no
  // tiene toda la tabla. `options === null` mientras se cargan.
  const [options, setOptions] = useState<DistinctValue[] | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [applyError, setApplyError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    authFetch(
      `${API_URL}/catalogs/${encodeURIComponent(catalogId)}/records/distinct?field=${encodeURIComponent(column.nombre_campo)}${reference ? "&by=presentacion" : ""}${estado ? `&estado=${estado}` : ""}${vigencia ? `&vigencia=${vigencia}` : ""}`
    )
      .then(async (response) => {
        if (!response.ok) {
          const body = await response.json().catch(() => ({}));

          throw new Error(userDetail(body.detail, "No se pudieron cargar los valores"));
        }

        return (await response.json()) as DistinctValuesResponse;
      })
      .then((result) => {
        if (!cancelled) {
          setOptions(toDistinctValues(result.values, tipo));
          setTruncated(result.truncated);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoadError(
            err instanceof Error ? err.message : "Ocurrió un error inesperado"
          );
        }
      });

    return () => {
      cancelled = true;
    };
  }, [catalogId, column.nombre_campo, tipo, reference, estado, vigencia]);

  const optionList = useMemo(() => options ?? [], [options]);

  // Con más valores distintos de los que el servidor devuelve no se puede
  // filtrar "por valores" (los que no se ven quedarían excluidos): queda el
  // rango o el texto "contiene".
  const valuesAvailable = options !== null && !truncated;

  const [term, setTerm] = useState(filter?.value || "");
  const [from, setFrom] = useState(filter?.from || "");
  const [to, setTo] = useState(filter?.to || "");
  const [min, setMin] = useState(filter?.min || "");
  const [max, setMax] = useState(filter?.max || "");
  // null = todavía sin tocar: se deriva de los valores cargados (o del filtro activo).
  const [touched, setTouched] = useState<Set<string> | null>(null);
  const checked = useMemo(
    () => touched ?? new Set(filter?.values ?? optionList.map((o) => o.key)),
    [touched, filter, optionList]
  );
  const setChecked = (
    update: Set<string> | ((current: Set<string>) => Set<string>)
  ) => setTouched(typeof update === "function" ? update(checked) : update);

  // M9-N1: el foco entra al panel al abrir y vuelve al disparador al cerrar, salvo que la persona ya lo haya llevado a otro sitio.
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const panel = panelRef.current;

    panel?.querySelector<HTMLElement>("input, select, button")?.focus({ preventScroll: true });

    return () => {
      if (!document.activeElement || document.activeElement === document.body || panel?.contains(document.activeElement)) {
        previous?.focus({ preventScroll: true });
      }
    };
  }, []);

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
    fieldFunction(column) === "estatus" && tipo === "BOOL"
      ? o.key === "true"
        ? "Activo"
        : o.key === "false"
          ? "Baja"
          : o.label
      : o.label;

  const visible = useMemo(
    () =>
      needle
        ? optionList.filter(
            (o) =>
              labelFor(o).toLowerCase().includes(needle) ||
              o.key.toLowerCase().includes(needle)
          )
        : optionList,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [optionList, needle]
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
          ? optionList.filter(
              (o) =>
                labelFor(o).toLowerCase().includes(lower) ||
                o.key.toLowerCase().includes(lower)
            )
          : optionList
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
  // Sin lista de valores utilizable (cargando, error o demasiados valores) no hay
  // restricción por valores: solo cuentan el rango y el texto.
  const allChecked = !valuesAvailable || checked.size === optionList.length;
  const canApply = !valuesAvailable || checked.size > 0;

  function handleApply() {
    setApplyError(null);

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
      const selected = optionList
        .filter((o) => checked.has(o.key))
        .map((o) => o.key);

      // En una columna de texto, lo escrito en el buscador ya se aplica como
      // "contiene" en el servidor: si lo marcado son justo esas coincidencias
      // no hace falta enviar la lista (que además puede ser muy larga).
      const onlyMatches =
        isText &&
        needle !== "" &&
        selected.length === visible.length &&
        visible.every((o) => checked.has(o.key));

      if (!onlyMatches) {
        if (selected.length > MAX_FILTER_VALUES) {
          setApplyError(
            `Elige como máximo ${MAX_FILTER_VALUES} valores, o usa el buscador / rango para acotar.`
          );

          return;
        }

        next.values = selected;
      }
    }

    onApply(isFilterActive(next) ? next : null);
  }

  return (
    <>
      <div className="fixed inset-0 z-40" onClick={onClose} />

      <div
        ref={panelRef}
        role="dialog"
        aria-label={`Filtrar ${column.etiqueta}`}
        style={{
          top: position.top,
          left: position.left,
          width: POPOVER_WIDTH,
          maxHeight: `calc(100vh - ${position.top}px - 8px)`,
        }}
        className="fixed z-50 overflow-y-auto rounded-lg border border-line bg-surface p-3 text-left text-ink shadow-ai-2"
      >
        <p className="text-xs font-semibold text-ink">{column.etiqueta}</p>

        {onSort && (
          <div role="group" aria-label={`Ordenar por ${column.etiqueta}`} className="mt-2 grid grid-cols-2 gap-2">
            {(["asc", "desc"] as const).map((direction) => (
              <button
                key={direction}
                type="button"
                aria-pressed={sort === direction}
                // Pulsar el orden activo lo quita: vuelven los mas recientes primero.
                onClick={() => onSort(sort === direction ? null : direction)}
                className={`rounded-lg border px-2 py-1 text-xs ${sort === direction ? "border-primary bg-primary text-on-primary" : "border-line text-ink hover:bg-primary/10"}`}
              >
                {sortLabel(direction, isDate, isNumber)}
              </button>
            ))}
          </div>
        )}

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
          {loadError ? (
            <p role="alert" className="text-xs text-danger">
              {loadError}
            </p>
          ) : options === null ? (
            <AutoInsightsLoader size="sm" label="Cargando valores…" />
          ) : truncated ? (
            <p className="text-xs text-muted">
              Esta columna tiene demasiados valores distintos para listarlos.
              Usa el buscador, el rango o el texto &quot;contiene&quot; para
              acotar.
            </p>
          ) : visible.length === 0 ? (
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
                      data-tooltip={labelFor(option)}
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

        {applyError && (
          <p role="alert" className="mt-2 text-xs text-danger">
            {applyError}
          </p>
        )}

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
              className="rounded-md bg-primary px-3 py-1 text-xs font-medium text-on-primary hover:bg-primary-hover disabled:cursor-not-allowed disabled:opacity-50"
            >
              Aplicar
            </button>
          </div>
        </div>
      </div>
    </>
  );
}
