"use client";

import { Pencil, SearchX } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";

import ColumnHeaderFilter from "@/components/ColumnHeaderFilter";
import DeleteRecordButton from "@/components/DeleteRecordButton";
import ImageStatus from "@/components/ImageStatus";
import VendorStatusToggle from "@/components/VendorStatusToggle";
import { useRecordsView } from "@/components/RecordsViewProvider";
import Badge from "@/components/ui/Badge";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import Pagination from "@/components/ui/Pagination";
import SearchInput from "@/components/ui/SearchInput";
import {
  tableClass,
  tbodyClass,
  tdClass,
  thStickyClass,
  trClass,
} from "@/components/ui/table";
import { useRole } from "@/components/Can";
import { authFetch } from "@/lib/authFetch";
import { isFilterActive, type ColumnFilter } from "@/lib/columnFilters";
import { canDeleteRecords, canEditRecords, hasRecordActions } from "@/lib/uiPermissions";
import type { CatalogField } from "@/services/catalogSchema";
import type { RecordsResponse } from "@/services/records";

interface RecordsTableProps {
  organizationId: string;
  catalogId: string;
  fields: CatalogField[];
  // Primera página (sin búsqueda ni filtros) que ya trae el servidor al cargar.
  initialRecords: Record<string, unknown>[];
  initialTotal: number;
  pageSize: number;
  hasEstadoFields: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

const SEARCH_DEBOUNCE_MS = 350;

const formatCount = (value: number) => value.toLocaleString("es-MX");

// Devuelve `value` una vez que deja de cambiar durante `delay` ms: la búsqueda
// no lanza una consulta a BigQuery por cada tecla.
function useDebouncedValue<T>(value: T, delay: number): T {
  const [debounced, setDebounced] = useState(value);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay);

    return () => clearTimeout(timer);
  }, [value, delay]);

  return debounced;
}

function CellValue({
  field,
  value,
}: {
  field: CatalogField;
  value: unknown;
}) {
  if (value === null || value === undefined || value === "") {
    return <span className="text-muted/60">-</span>;
  }

  if (field.tipo.toUpperCase() === "BOOL") {
    const on = Boolean(value);

    if (field.nombre_campo === "ESTATUS") {
      return <Badge tone={on ? "success" : "danger"}>{on ? "Activo" : "Baja"}</Badge>;
    }

    return <Badge tone={on ? "success" : "neutral"}>{on ? "Sí" : "No"}</Badge>;
  }

  const text = String(value);

  return (
    <span className="block max-w-[20rem] truncate" title={text}>
      {text}
    </span>
  );
}

export default function RecordsTable({
  organizationId,
  catalogId,
  fields,
  initialRecords,
  initialTotal,
  pageSize,
  hasEstadoFields,
}: RecordsTableProps) {
  const { search, setSearch, filters, setFilters } = useRecordsView();
  const scrollRef = useRef<HTMLDivElement>(null);

  // Rol efectivo (sesion del backend): VIEWER es solo lectura, asi que no recibe controles que modifiquen registros ni la columna ACCIONES vacia.
  // El backend vuelve a autorizar cada peticion.
  const role = useRole(organizationId);
  const showEdit = canEditRecords(role);
  const showDelete = canDeleteRecords(role);
  const showActions = hasRecordActions(role);

  function applyFilter(fieldName: string, next: ColumnFilter | null) {
    const rest = filters.filter((f) => f.field !== fieldName);

    setFilters(next ? [...rest, next] : rest);
  }

  const activeFilters = useMemo(
    () => filters.filter(isFilterActive),
    [filters]
  );
  const activeFilterCount = activeFilters.length;

  // A-09: búsqueda, filtros y paginación los ejecuta el servidor (BigQuery). La
  // búsqueda se envía una vez que el usuario deja de escribir.
  const debouncedSearch = useDebouncedValue(search.trim(), SEARCH_DEBOUNCE_MS);
  const hasView = Boolean(debouncedSearch) || activeFilterCount > 0;

  // La página pedida solo vale para la búsqueda y los filtros con los que se
  // eligió: si cambian, se vuelve a la página 1.
  const viewKey = `${debouncedSearch}\u0000${JSON.stringify(activeFilters)}`;
  const defaultViewKey = `\u0000${JSON.stringify([])}`;
  const [pageState, setPageState] = useState({ page: 1, key: viewKey });
  const currentPage = pageState.key === viewKey ? pageState.page : 1;

  const [view, setView] = useState({
    records: initialRecords,
    total: initialTotal,
    totalUnfiltered: initialTotal,
  });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Los datos iniciales del servidor valen mientras no se cambie de vista. Tras
  // editar o borrar (router.refresh()) llegan datos nuevos: si se sigue en la
  // vista inicial se usan; si no, se vuelve a pedir la vista actual.
  const usingInitial = useRef(true);
  const firstRender = useRef(true);
  const [refreshToken, setRefreshToken] = useState(0);

  useEffect(() => {
    if (firstRender.current) {
      firstRender.current = false;

      return;
    }

    if (usingInitial.current) {
      setView({
        records: initialRecords,
        total: initialTotal,
        totalUnfiltered: initialTotal,
      });
    } else {
      setRefreshToken((token) => token + 1);
    }
  }, [initialRecords, initialTotal]);

  useEffect(() => {
    if (
      usingInitial.current &&
      currentPage === 1 &&
      viewKey === defaultViewKey
    ) {
      return;
    }

    usingInitial.current = false;

    const controller = new AbortController();
    const params = new URLSearchParams({
      limit: String(pageSize),
      offset: String((currentPage - 1) * pageSize),
    });

    if (debouncedSearch) {
      params.set("search", debouncedSearch);
    }

    if (activeFilters.length > 0) {
      params.set("filters", JSON.stringify(activeFilters));
    }

    setLoading(true);
    setError(null);

    authFetch(
      `${API_URL}/catalogs/${encodeURIComponent(catalogId)}/records?${params.toString()}`,
      { signal: controller.signal }
    )
      .then(async (response) => {
        if (!response.ok) {
          const body = await response.json().catch(() => ({}));

          throw new Error(
            body.detail || "No se pudieron cargar los registros"
          );
        }

        return (await response.json()) as RecordsResponse;
      })
      .then((result) => {
        const pages = Math.max(1, Math.ceil(result.total / pageSize));

        // Si la página quedó fuera de rango (p. ej. al borrar el último registro
        // de la última página), se pide la última que sí existe.
        if (result.data.length === 0 && result.total > 0 && currentPage > pages) {
          setPageState({ page: pages, key: viewKey });

          return;
        }

        setView({
          records: result.data,
          total: result.total,
          totalUnfiltered: result.total_unfiltered,
        });
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }

        setError(
          err instanceof Error ? err.message : "Ocurrió un error inesperado"
        );
        setLoading(false);
      });

    return () => controller.abort();
    // activeFilters y debouncedSearch ya están representados por viewKey.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalogId, pageSize, currentPage, viewKey, refreshToken]);

  const totalPages = Math.max(1, Math.ceil(view.total / pageSize));

  const start = (currentPage - 1) * pageSize;
  const pageRecords = view.records;

  const firstShown = view.total === 0 ? 0 : start + 1;
  // Nunca por encima del total: mientras llega la página nueva siguen las filas anteriores y el rango se leería «51–100 de 60».
  const lastShown = Math.min(start + pageRecords.length, view.total);

  function goToPage(page: number) {
    setPageState({ page, key: viewKey });
    scrollRef.current?.scrollTo({ top: 0 });
  }

  return (
    <div>
      <div className="flex flex-wrap items-center gap-3 border-b border-line p-4">
        <SearchInput
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Buscar en todos los campos..."
          aria-label="Buscar en todos los campos"
          className="max-w-md flex-1"
        />

        {activeFilterCount > 0 && (
          <button
            type="button"
            onClick={() => setFilters([])}
            className="text-sm font-semibold text-primary underline-offset-2 hover:underline"
          >
            Limpiar filtros ({activeFilterCount})
          </button>
        )}
      </div>

      {error && (
        <p
          role="alert"
          className="border-b border-line bg-danger-soft px-4 py-2 text-sm text-danger"
        >
          {error}
        </p>
      )}

      <div
        ref={scrollRef}
        aria-busy={loading}
        className={`max-h-[65vh] overflow-auto transition-opacity ${
          loading ? "opacity-60" : ""
        }`}
      >
        <table className={tableClass}>
          <thead>
            <tr>
              {fields.map((field) => (
                <th key={field.campo_id} className={thStickyClass}>
                  {field.etiqueta}

                  {/* Campo calculado: valor de solo lectura que sale de la vista; filtra y ordena como cualquier columna (lo ejecuta el backend). */}
                  {field.calculado && <CalculatedBadge compact />}

                  {field.tipo.toUpperCase() !== "IMAGEN" && (
                    <ColumnHeaderFilter
                      column={field}
                      catalogId={catalogId}
                      filter={filters.find(
                        (f) => f.field === field.nombre_campo
                      )}
                      onApply={(next) => applyFilter(field.nombre_campo, next)}
                    />
                  )}
                </th>
              ))}

              {showActions && <th className={thStickyClass}>Acciones</th>}
            </tr>
          </thead>

          <tbody className={tbodyClass}>
            {pageRecords.length === 0 && !loading && (
              <tr>
                <td colSpan={fields.length + (showActions ? 1 : 0)} className="px-4 py-12">
                  <div className="flex flex-col items-center text-center">
                    <span className="flex h-12 w-12 items-center justify-center rounded-full bg-primary-soft text-primary">
                      <SearchX className="h-6 w-6" aria-hidden="true" />
                    </span>

                    <p className="mt-3 text-sm font-semibold text-ink">
                      Sin resultados
                    </p>

                    <p className="mt-1 text-sm text-muted">
                      No hay registros que cumplan la búsqueda y los filtros
                      elegidos.
                    </p>
                  </div>
                </td>
              </tr>
            )}

            {pageRecords.map((record, index) => {
              const registroId = String(record["registro_id"]);

              return (
                <tr key={registroId || index} className={trClass}>
                  {fields.map((field, fieldIndex) => {
                    const value = record[field.nombre_campo];
                    const fieldType = field.tipo.toUpperCase();

                    return (
                      <td key={field.campo_id} className={fieldIndex === 0 ? `${tdClass} font-medium` : tdClass}>
                        {fieldType === "IMAGEN" ? (
                          <ImageStatus
                            catalogId={catalogId}
                            registroId={registroId}
                            fieldName={field.nombre_campo}
                          />
                        ) : (
                          <CellValue field={field} value={value} />
                        )}
                      </td>
                    );
                  })}

                  {showActions && (
                  <td className={tdClass}>
                    <div className="flex items-center gap-1.5">
                      {showEdit && (
                        <Link
                          href={`/organizations/${organizationId}/catalogs/${catalogId}/records/${registroId}/edit`}
                          title="Editar registro"
                          aria-label="Editar registro"
                          className="inline-flex h-8 min-w-8 items-center justify-center gap-1.5 rounded-lg border border-line px-2 text-xs font-semibold text-primary transition hover:border-primary/40 hover:bg-primary-soft lg:px-3"
                        >
                          <Pencil className="h-4 w-4" aria-hidden="true" />
                          <span className="hidden lg:inline">Editar</span>
                        </Link>
                      )}

                      {showDelete && (
                        <DeleteRecordButton
                          catalogId={catalogId}
                          registroId={registroId}
                        />
                      )}

                      {showEdit && hasEstadoFields && (
                        <VendorStatusToggle
                          catalogId={catalogId}
                          registroId={registroId}
                          estatus={Boolean(record["ESTATUS"])}
                          fechaBaja={
                            record["FECHA_BAJA"]
                              ? String(record["FECHA_BAJA"])
                              : null
                          }
                        />
                      )}
                    </div>
                  </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-3">
        <p className="text-sm text-muted" aria-live="polite">
          {view.total === 0 ? (
            <>
              0 registros coinciden · {formatCount(view.totalUnfiltered)} en
              total
            </>
          ) : hasView ? (
            <>
              Mostrando{" "}
              <strong className="font-semibold text-ink">
                {formatCount(firstShown)}–{formatCount(lastShown)}
              </strong>{" "}
              de {formatCount(view.total)} registros filtrados ·{" "}
              {formatCount(view.totalUnfiltered)} en total
            </>
          ) : (
            <>
              Mostrando{" "}
              <strong className="font-semibold text-ink">
                {formatCount(firstShown)}–{formatCount(lastShown)}
              </strong>{" "}
              de {formatCount(view.total)} registros
            </>
          )}
        </p>

        <Pagination
          page={currentPage}
          totalPages={totalPages}
          onPageChange={goToPage}
        />
      </div>
    </div>
  );
}
