"use client";

import { Download, FileSpreadsheet, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { useRole } from "@/components/Can";
import { useRecordsView } from "@/components/RecordsViewProvider";
import ButtonGroup from "@/components/ui/ButtonGroup";
import LoadingButton from "@/components/ui/LoadingButton";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { MSG_EXPORT_NOT_IMPORTABLE } from "@/lib/calculatedFields";
import { DEFAULT_EXPORT_SCOPE, EXPORT_SCOPE_HELP, EXPORT_SCOPE_LABELS, exportScopeFor, exportVigenciaParam, recordStateParam, type ExportScope } from "@/lib/catalogVigencia";
import { readTemporalFailure } from "@/lib/temporalErrors";
import { canViewHistory } from "@/lib/uiPermissions";
import { useSubmitGuard } from "@/lib/useGuardedAction";
import {
  describeFilter,
  isFilterActive,
  type FilterableColumn,
} from "@/lib/columnFilters";
import Alert from "@/components/ui/Alert";

interface ExportButtonProps {
  organizationId: string;
  catalogId: string;
  catalogName: string;
  columns: FilterableColumn[];
  // Catalogo con historial por vigencia: permite elegir entre el estado actual (por omision) y el historial completo.
  historic?: boolean;
  // Conserva bajas: se exporta el mismo estado (Activos / Inactivos / Todos) que muestra la tabla.
  retains?: boolean;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function ExportButton({
  organizationId,
  catalogId,
  catalogName,
  columns,
  historic = false,
  retains = false,
}: ExportButtonProps) {
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<string[]>(
    columns.map((c) => c.nombre_campo)
  );
  const { search, setSearch, filters, setFilters, recordState, listScope } = useRecordsView();
  const seesHistory = canViewHistory(useRole(organizationId));
  const [format, setFormat] = useState<"xlsx" | "csv">("xlsx");
  const [scope, setScope] = useState<ExportScope>(DEFAULT_EXPORT_SCOPE);
  const panelScope = exportScopeFor(listScope, seesHistory ? scope : DEFAULT_EXPORT_SCOPE);
  // La opcion «actual» sigue a la tabla (estado actual o bajas); el historial completo es solo para quien puede verlo.
  const scopeOptions: ExportScope[] = [exportScopeFor(listScope, DEFAULT_EXPORT_SCOPE), ...(seesHistory ? (["historico"] as const) : [])];
  const [downloading, setDownloading] = useState<"quick" | "panel" | null>(null);
  const submitGuard = useSubmitGuard();
  const [error, setError] = useState<string | null>(null);

  const allSelected = selected.length === columns.length;
  const hasCalculated = columns.some((column) => column.calculado === true);
  const activeFilters = filters.filter(isFilterActive);

  // Solo posición del panel: se alinea al botón sin salirse de la pantalla.
  const buttonRef = useRef<HTMLButtonElement>(null);
  const [layout, setLayout] = useState({ left: 0, width: 416 });

  function toggleOpen() {
    if (!open) {
      const rect = buttonRef.current?.getBoundingClientRect();

      if (rect) {
        const width = Math.min(416, window.innerWidth - 16);
        const desired = Math.max(
          8,
          Math.min(rect.left, window.innerWidth - width - 8)
        );

        setLayout({ left: desired - rect.left, width });
      }
    }

    setOpen(!open);
  }

  useEffect(() => {
    if (!open) {
      return;
    }

    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
      }
    }

    window.addEventListener("keydown", handleKey);

    return () => window.removeEventListener("keydown", handleKey);
  }, [open]);

  function toggle(name: string) {
    setSelected((current) =>
      current.includes(name)
        ? current.filter((n) => n !== name)
        : [...current, name]
    );
  }

  // `quick`: exportacion rapida (Excel, todas las columnas, registros actuales) de lo que se ve; sin ella, lo elegido en el panel.
  async function handleDownload(quick = false) {
    if (!submitGuard.tryStart()) {
      return;
    }

    const fileFormat = quick ? "xlsx" : format;
    // La rapida nunca incluye el historial completo: ese se elige a proposito en el panel.
    const fileScope: ExportScope = quick ? exportScopeFor(listScope, DEFAULT_EXPORT_SCOPE) : panelScope;

    setDownloading(quick ? "quick" : "panel");
    setError(null);

    try {
      const params = new URLSearchParams({ format: fileFormat });

      if (!quick && !allSelected) {
        params.set("columns", selected.join(","));
      }

      if (activeFilters.length > 0) {
        params.set("filters", JSON.stringify(activeFilters));
      }

      if (search.trim()) {
        params.set("search", search.trim());
      }

      const vigencia = exportVigenciaParam(historic, fileScope);

      if (vigencia) {
        params.set("vigencia", vigencia);
      }

      const estado = recordStateParam(retains, recordState);

      if (estado) {
        params.set("estado", estado);
      }

      const response = await authFetch(
        `${API_URL}/catalogs/${catalogId}/export?${params.toString()}`
      );

      if (!response.ok) {
        throw new Error((await readTemporalFailure(response, "No se pudo exportar")).message);
      }

      const blob = await response.blob();

      const safeName =
        catalogName
          .normalize("NFD")
          .replace(/[̀-ͯ]/g, "")
          .replace(/[^A-Za-z0-9_-]+/g, "_")
          .replace(/^_+|_+$/g, "") || "catalogo";

      const date = new Date().toISOString().slice(0, 10);

      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");

      link.href = url;
      link.download = `${safeName}${historic && fileScope === "historico" ? "_historial" : ""}_${date}.${fileFormat}`;
      document.body.appendChild(link);
      link.click();
      link.remove();

      URL.revokeObjectURL(url);
      setOpen(false);

    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Ocurrió un error inesperado"
      );
    } finally {
      submitGuard.finish();
      setDownloading(null);
    }
  }


  return (
    <div className="relative flex flex-wrap gap-2">
      <LoadingButton variant="secondary" loading={downloading === "quick"} loadingLabel="Exportando..." disabled={downloading !== null} onClick={() => void handleDownload(true)}>
        <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />
        Exportar a Excel
      </LoadingButton>

      {error && !open && (
        <Alert tone="danger" className="absolute left-0 top-full z-40 mt-2 w-72 text-left shadow-ai-2">
          {error}
        </Alert>
      )}

      <button
        ref={buttonRef}
        type="button"
        onClick={toggleOpen}
        aria-expanded={open}
        className={btnSecondary}
      >
        <Download className="h-4 w-4" aria-hidden="true" />
        Exportar
      </button>

      {open && (
        <div
          style={{ left: layout.left, width: layout.width }}
          className="absolute z-40 mt-2 max-h-[80vh] overflow-y-auto rounded-lg border border-line bg-surface p-4 text-left shadow-ai-2"
        >
          <div className="flex items-center justify-between">
            <p className="text-sm font-semibold text-ink">
              Columnas a exportar
            </p>

            <button
              type="button"
              onClick={() =>
                setSelected(
                  allSelected ? [] : columns.map((c) => c.nombre_campo)
                )
              }
              className="text-xs font-semibold text-primary underline-offset-2 hover:underline"
            >
              {allSelected ? "Quitar todas" : "Seleccionar todas"}
            </button>
          </div>

          <div className="mt-3 max-h-48 space-y-2 overflow-y-auto pr-1">
            {columns.map((column) => (
              <label
                key={column.nombre_campo}
                className="flex items-center gap-2 text-sm text-ink"
              >
                <input
                  type="checkbox"
                  checked={selected.includes(column.nombre_campo)}
                  onChange={() => toggle(column.nombre_campo)}
                  className="h-4 w-4 rounded border-line accent-primary"
                />
                <span>
                  {column.etiqueta}{" "}
                  <span className="text-xs text-muted">
                    {column.nombre_campo}
                  </span>
                </span>
              </label>
            ))}
          </div>

          <div className="mt-4 border-t border-line pt-3">
            <p className="text-sm font-semibold text-ink">Filas</p>

            {activeFilters.length === 0 && !search.trim() ? (
              <p className="mt-1 text-xs text-muted">
                Se exportan todos los registros. Para exportar solo una parte,
                filtra la tabla desde las cabeceras (el icono de embudo) y
                vuelve aquí: se exporta lo que ves en pantalla.
              </p>
            ) : (
              <div className="mt-2 space-y-1 rounded-md border border-primary-soft-border bg-primary-soft px-3 py-2 text-xs text-ink">
                <p className="text-muted">
                  Se exportan todos los registros que cumplen la búsqueda y los
                  filtros (no solo la página visible):
                </p>

                {search.trim() && <p>Búsqueda: &quot;{search.trim()}&quot;</p>}

                {activeFilters.map((filter) => {
                  const column = columns.find(
                    (c) => c.nombre_campo === filter.field
                  );

                  return column ? (
                    <p key={filter.field}>{describeFilter(filter, column)}</p>
                  ) : null;
                })}

                <button
                  type="button"
                  onClick={() => {
                    setSearch("");
                    setFilters([]);
                  }}
                  className="pt-1 font-semibold text-primary underline-offset-2 hover:underline"
                >
                  Quitar búsqueda y filtros
                </button>
              </div>
            )}
          </div>

          {historic && scopeOptions.length > 1 && (
            <fieldset className="mt-4 border-t border-line pt-3" data-export-scope>
              <legend className="text-sm font-semibold text-ink">Exportar:</legend>

              <div className="mt-2 space-y-2 text-sm text-ink">
                {scopeOptions.map((option) => (
                  <label key={option} className="flex items-start gap-2">
                    <input
                      type="radio"
                      name="export_scope"
                      checked={panelScope === option}
                      onChange={() => setScope(option)}
                      className="mt-1 accent-primary"
                    />
                    <span>
                      {EXPORT_SCOPE_LABELS[option]}
                      {option === "actual" && <span className="text-muted"> (por omisión)</span>}
                      <span className="block text-xs text-muted">{EXPORT_SCOPE_HELP[option]}</span>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          )}

          <div className="mt-4 border-t border-line pt-3">
            <p className="text-sm font-semibold text-ink">Formato</p>

            <div className="mt-2 flex gap-4 text-sm text-ink">
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name="export_format"
                  checked={format === "xlsx"}
                  onChange={() => setFormat("xlsx")}
                  className="accent-primary"
                />
                Excel (.xlsx)
              </label>

              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name="export_format"
                  checked={format === "csv"}
                  onChange={() => setFormat("csv")}
                  className="accent-primary"
                />
                CSV
              </label>
            </div>
          </div>

          {historic && panelScope === "historico" && (
            <p className="mt-3 text-xs text-muted">El historial completo es de consulta: no es un archivo de importación.</p>
          )}

          {hasCalculated ? (
            // Con campos calculados el export es de consulta (lleva sus valores finales) y NO es reimportable: la fuente de un archivo de importacion es la plantilla.
            <p className="mt-3 text-xs text-muted">{MSG_EXPORT_NOT_IMPORTABLE}</p>
          ) : (
            !allSelected && (
              <p className="mt-3 text-xs text-muted">
                Para volver a importar el archivo con &quot;actualizar&quot;, exporta todas las columnas.
              </p>
            )
          )}

          {error && (
            <Alert tone="danger" className="mt-3">
              {error}
            </Alert>
          )}

          <ButtonGroup className="mt-4">
            <button
              type="button"
              onClick={() => setOpen(false)}
              disabled={downloading !== null}
              className={`${btnSecondary} ${btnSmall}`}
            >
              <X className="h-4 w-4" aria-hidden="true" />
              Cancelar
            </button>

            <LoadingButton
              className={btnSmall}
              icon={<Download className="h-4 w-4" aria-hidden="true" />}
              onClick={() => void handleDownload()}
              loading={downloading === "panel"}
              loadingLabel="Preparando exportación..."
              disabled={selected.length === 0 || downloading !== null}
            >
              Descargar
            </LoadingButton>
          </ButtonGroup>
        </div>
      )}
    </div>
  );
}
