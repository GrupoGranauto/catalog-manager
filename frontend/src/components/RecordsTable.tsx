"use client";

import { Pencil, SearchX } from "lucide-react";
import Link from "next/link";
import { useMemo, useRef, useState } from "react";

import ColumnHeaderFilter from "@/components/ColumnHeaderFilter";
import DeleteRecordButton from "@/components/DeleteRecordButton";
import ImageStatus from "@/components/ImageStatus";
import VendorStatusToggle from "@/components/VendorStatusToggle";
import { useRecordsView } from "@/components/RecordsViewProvider";
import Badge from "@/components/ui/Badge";
import Pagination from "@/components/ui/Pagination";
import SearchInput from "@/components/ui/SearchInput";
import {
  tableClass,
  tbodyClass,
  tdClass,
  thStickyClass,
  trClass,
} from "@/components/ui/table";
import {
  applyColumnFilters,
  isFilterActive,
  type ColumnFilter,
} from "@/lib/columnFilters";
import type { CatalogField } from "@/services/catalogSchema";

interface RecordsTableProps {
  organizationId: string;
  catalogId: string;
  fields: CatalogField[];
  records: Record<string, unknown>[];
  hasEstadoFields: boolean;
}

// Registros por página. La paginación es solo de presentación: la lista
// completa ya está cargada y búsqueda/filtros se aplican antes de paginar.
const PAGE_SIZE = 50;

const formatCount = (value: number) => value.toLocaleString("es-MX");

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
  records,
  hasEstadoFields,
}: RecordsTableProps) {
  const { search, setSearch, filters, setFilters } = useRecordsView();
  const scrollRef = useRef<HTMLDivElement>(null);

  function applyFilter(fieldName: string, next: ColumnFilter | null) {
    const rest = filters.filter((f) => f.field !== fieldName);

    setFilters(next ? [...rest, next] : rest);
  }

  const activeFilterCount = filters.filter(isFilterActive).length;
  const hasView = Boolean(search.trim()) || activeFilterCount > 0;

  const filteredRecords = useMemo(() => {
    const term = search.trim().toLowerCase();

    const byFilters = applyColumnFilters(records, fields, filters);

    if (!term) {
      return byFilters;
    }

    return byFilters.filter((record) =>
      fields.some((field) => {
        const value = record[field.nombre_campo];

        if (value === null || value === undefined) {
          return false;
        }

        return String(value).toLowerCase().includes(term);
      })
    );
  }, [records, fields, search, filters]);

  // Paginación en el cliente. La página guardada solo vale para la búsqueda y
  // los filtros con los que se eligió: si cambian, se vuelve a la página 1.
  // Y si la página queda fuera de rango (p. ej. al borrar registros), se ajusta.
  const viewKey = `${search}\u0000${JSON.stringify(filters)}`;
  const [pageState, setPageState] = useState({ page: 1, key: viewKey });

  const requestedPage = pageState.key === viewKey ? pageState.page : 1;
  const totalPages = Math.max(1, Math.ceil(filteredRecords.length / PAGE_SIZE));
  const currentPage = Math.min(requestedPage, totalPages);

  const start = (currentPage - 1) * PAGE_SIZE;
  const pageRecords = filteredRecords.slice(start, start + PAGE_SIZE);

  const firstShown = filteredRecords.length === 0 ? 0 : start + 1;
  const lastShown = start + pageRecords.length;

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

      <div ref={scrollRef} className="max-h-[65vh] overflow-auto">
        <table className={tableClass}>
          <thead>
            <tr>
              {fields.map((field) => (
                <th key={field.campo_id} className={thStickyClass}>
                  {field.etiqueta}

                  {field.tipo.toUpperCase() !== "IMAGEN" && (
                    <ColumnHeaderFilter
                      column={field}
                      records={records}
                      filter={filters.find(
                        (f) => f.field === field.nombre_campo
                      )}
                      onApply={(next) => applyFilter(field.nombre_campo, next)}
                    />
                  )}
                </th>
              ))}

              <th className={thStickyClass}>Acciones</th>
            </tr>
          </thead>

          <tbody className={tbodyClass}>
            {filteredRecords.length === 0 && (
              <tr>
                <td colSpan={fields.length + 1} className="px-4 py-12">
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
                  {fields.map((field) => {
                    const value = record[field.nombre_campo];
                    const fieldType = field.tipo.toUpperCase();

                    return (
                      <td key={field.campo_id} className={tdClass}>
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

                  <td className={tdClass}>
                    <div className="flex items-center gap-1.5">
                      <Link
                        href={`/organizations/${organizationId}/catalogs/${catalogId}/records/${registroId}/edit`}
                        title="Editar registro"
                        aria-label="Editar registro"
                        className="inline-flex h-8 min-w-8 items-center justify-center gap-1.5 rounded-lg border border-line px-2 text-xs font-semibold text-primary transition hover:border-primary/40 hover:bg-primary-soft lg:px-3"
                      >
                        <Pencil className="h-4 w-4" aria-hidden="true" />
                        <span className="hidden lg:inline">Editar</span>
                      </Link>

                      <DeleteRecordButton
                        catalogId={catalogId}
                        registroId={registroId}
                      />

                      {hasEstadoFields && (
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
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line px-4 py-3">
        <p className="text-sm text-muted" aria-live="polite">
          {filteredRecords.length === 0 ? (
            <>
              0 registros coinciden · {formatCount(records.length)} en total
            </>
          ) : hasView ? (
            <>
              Mostrando{" "}
              <strong className="font-semibold text-ink">
                {formatCount(firstShown)}–{formatCount(lastShown)}
              </strong>{" "}
              de {formatCount(filteredRecords.length)} registros filtrados ·{" "}
              {formatCount(records.length)} en total
            </>
          ) : (
            <>
              Mostrando{" "}
              <strong className="font-semibold text-ink">
                {formatCount(firstShown)}–{formatCount(lastShown)}
              </strong>{" "}
              de {formatCount(records.length)} registros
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
