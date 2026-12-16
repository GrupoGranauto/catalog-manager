"use client";

import { Bookmark, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { useRole } from "@/components/Can";
import { useRecordsView } from "@/components/RecordsViewProvider";
import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import Modal from "@/components/ui/Modal";
import { btnIconDanger, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { authFetch } from "@/lib/authFetch";
import { RECORD_STATE_LABELS } from "@/lib/catalogVigencia";
import { filterChipLabel, isFilterActive } from "@/lib/columnFilters";
import { applicableView, currentDefinition, defaultSet, isUntouched, type SavedSet, type SavedSetsResponse, type ViewDefinition } from "@/lib/savedFilters";
import { canManageCatalog } from "@/lib/uiPermissions";
import type { CatalogField } from "@/services/catalogSchema";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

interface SavedFiltersProps {
  organizationId: string;
  catalogId: string;
  fields: CatalogField[];
  retains: boolean;
}

async function requestSets(url: string, init?: RequestInit, failure = "No se pudieron guardar los filtros"): Promise<SavedSetsResponse> {
  const response = await authFetch(url, init);
  const body = await response.json().catch(() => null);

  if (!response.ok || !body) {
    throw new Error(typeof body?.detail === "string" ? body.detail : failure);
  }

  return body as SavedSetsResponse;
}

// «Filtros guardados»: aplicar el predeterminado o un conjunto propio, restablecer, guardar la vista actual y eliminar (los propios; el del catalogo, solo administracion). Sin la tabla de metadata (o si no se pueden leer) no se ofrece.
export default function SavedFilters({ organizationId, catalogId, fields, retains }: SavedFiltersProps) {
  const { search, setSearch, filters, setFilters, recordState, setRecordState } = useRecordsView();
  const canManage = canManageCatalog(useRole(organizationId));
  const base = `${API_URL}/catalogs/${encodeURIComponent(catalogId)}`;

  const [data, setData] = useState<SavedSetsResponse | null>(null);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [asDefault, setAsDefault] = useState(false);
  const [saving, setSaving] = useState<"personal" | "catalog" | null>(null);
  // Conjunto por eliminar (con su confirmacion abierta) y si la eliminacion esta en curso.
  const [doomed, setDoomed] = useState<{ set: SavedSet; label: string; ofCatalog: boolean } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [notice, setNotice] = useState<{ tone: "success" | "danger" | "warning"; text: string } | null>(null);

  const view = { search, filters, recordState };
  const viewRef = useRef(view);

  useEffect(() => {
    viewRef.current = { search, filters, recordState };
  });

  // Los campos cambian de identidad en cada recarga del servidor; solo importan sus nombres.
  const fieldNames = fields.map((field) => field.nombre_campo).join(" ");

  const apply = useCallback(
    (definition: ViewDefinition) => {
      const next = applicableView(definition, fieldNames.split(" "), retains);

      setSearch(next.search);
      setFilters(next.filters);
      setRecordState(next.recordState);

      return next.omitted;
    },
    [fieldNames, retains, setSearch, setFilters, setRecordState],
  );

  const applyRef = useRef(apply);

  useEffect(() => {
    applyRef.current = apply;
  }, [apply]);

  // Al abrir el catalogo: se leen los conjuntos y se aplica el predeterminado, salvo que la persona ya haya tocado la vista mientras llegaban.
  useEffect(() => {
    let cancelled = false;

    requestSets(`${base}/filter-sets`)
      .then((result) => {
        if (cancelled) {
          return;
        }

        setData(result);

        const preset = defaultSet(result);

        if (preset && isUntouched(viewRef.current)) {
          applyRef.current(preset.definition);
        }
      })
      .catch(() => undefined);

    return () => {
      cancelled = true;
    };
  }, [base]);

  if (!data?.available) {
    return null;
  }

  const active = filters.filter(isFilterActive);
  const summary = [
    ...(search.trim() ? [`Búsqueda: “${search.trim()}”`] : []),
    ...active.map((filter) => {
      const column = fields.find((field) => field.nombre_campo === filter.field);

      return filterChipLabel(filter, column?.etiqueta ?? filter.field, column?.tipo ?? "STRING");
    }),
    ...(retains ? [`Estado: ${RECORD_STATE_LABELS[recordState]}`] : []),
  ];
  const entries: { set: SavedSet; label: string; tag: string | null; ofCatalog: boolean }[] = [
    ...(data.catalog_default ? [{ set: data.catalog_default, label: data.catalog_default.name, tag: "Catálogo", ofCatalog: true }] : []),
    ...data.sets.map((set) => ({ set, label: set.name, tag: set.default ? "Mi predeterminado" : null, ofCatalog: false })),
  ];

  // Eliminar no cambia lo que se esta viendo en la tabla: solo quita el conjunto guardado.
  async function remove() {
    if (!doomed || deleting) {
      return;
    }

    setDeleting(true);
    setNotice(null);

    try {
      const path = doomed.ofCatalog ? "filter-default" : `filter-sets/${encodeURIComponent(doomed.set.id)}`;
      const result = await requestSets(`${base}/${path}`, { method: "DELETE" }, "No se pudo eliminar el conjunto de filtros");

      setData(result);
      setNotice({ tone: "success", text: doomed.ofCatalog ? "Predeterminado del catálogo eliminado." : "Conjunto eliminado." });
    } catch (error) {
      setNotice({ tone: "danger", text: error instanceof Error ? error.message : "No se pudo eliminar el conjunto de filtros" });
    } finally {
      setDeleting(false);
      setDoomed(null);
    }
  }

  function choose(definition: ViewDefinition) {
    const omitted = apply(definition);

    if (omitted > 0) {
      setNotice({ tone: "warning", text: "Se omitieron filtros de campos que ya no existen." });
      return;
    }

    setOpen(false);
  }

  function reset() {
    choose(defaultSet(data)?.definition ?? { search: "", filters: [] });
  }

  async function save(kind: "personal" | "catalog") {
    const definition = currentDefinition({ search, filters: active, recordState }, retains);

    setSaving(kind);
    setNotice(null);

    try {
      const result = await requestSets(`${base}/${kind === "personal" ? "filter-sets" : "filter-default"}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(kind === "personal" ? { name, definition, default: asDefault } : { definition }),
      });

      setData(result);
      setName("");
      setAsDefault(false);
      setNotice({ tone: "success", text: kind === "personal" ? "Conjunto guardado." : "Predeterminado del catálogo actualizado." });
    } catch (error) {
      setNotice({ tone: "danger", text: error instanceof Error ? error.message : "No se pudieron guardar los filtros" });
    } finally {
      setSaving(null);
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => {
          setNotice(null);
          setOpen(true);
        }}
        aria-haspopup="dialog"
        className={`${btnSecondary} ${btnSmall}`}
      >
        <Bookmark className="h-4 w-4" aria-hidden="true" />
        Filtros guardados
      </button>

      <Modal open={open} title="Filtros guardados" description="Aplica un conjunto o guarda la vista actual. Tus conjuntos solo los ves tú." onClose={() => setOpen(false)}>
        <div className="space-y-4" data-saved-filters>
          {entries.length === 0 ? (
            <p className="text-sm text-muted">Todavía no hay conjuntos guardados.</p>
          ) : (
            <ul className="max-h-56 divide-y divide-line overflow-y-auto" aria-label="Conjuntos disponibles">
              {entries.map(({ set, label, tag, ofCatalog }) => (
                <li key={set.id} className="flex items-center justify-between gap-3 py-2">
                  <span className="flex min-w-0 items-center gap-2 text-sm text-ink">
                    <span className="truncate">{label}</span>
                    {tag && <Badge tone="neutral">{tag}</Badge>}
                  </span>
                  <span className="flex shrink-0 items-center gap-2">
                    <button type="button" onClick={() => choose(set.definition)} aria-label={`Aplicar ${label}`} className={`${btnSecondary} ${btnSmall}`}>
                      Aplicar
                    </button>
                    {(!ofCatalog || canManage) && (
                      <button type="button" onClick={() => setDoomed({ set, label, ofCatalog })} aria-label={`Eliminar ${label}`} title="Eliminar" className={btnIconDanger}>
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </button>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}

          <div className="flex justify-end">
            <button type="button" onClick={reset} className={`${btnSecondary} ${btnSmall}`}>
              Restablecer
            </button>
          </div>

          <form
            className="space-y-3 border-t border-line pt-4"
            onSubmit={(event) => {
              event.preventDefault();
              void save("personal");
            }}
          >
            <p className="text-sm font-semibold text-ink">Guardar la vista actual</p>
            <p className="text-xs text-muted">{summary.length > 0 ? summary.join(" · ") : "Sin búsqueda ni filtros."}</p>

            <FormField label="Nombre" htmlFor="saved_filter_name" hint="Con un nombre existente se sustituye ese conjunto.">
              <input id="saved_filter_name" type="text" value={name} maxLength={60} onChange={(event) => setName(event.target.value)} className={inputClass} />
            </FormField>

            <label className="flex items-center gap-2 text-sm text-ink">
              <input type="checkbox" checked={asDefault} onChange={(event) => setAsDefault(event.target.checked)} className="h-4 w-4 rounded border-line accent-primary" />
              Usar como mi predeterminado
            </label>

            {notice && (
              <Alert tone={notice.tone} role={notice.tone === "success" ? "status" : "alert"}>
                {notice.text}
              </Alert>
            )}

            <div className="flex flex-wrap justify-end gap-2">
              {canManage && (
                <LoadingButton variant="secondary" className={btnSmall} loading={saving === "catalog"} loadingLabel="Guardando..." disabled={saving !== null} onClick={() => void save("catalog")}>
                  Fijar como predeterminado del catálogo
                </LoadingButton>
              )}
              <LoadingButton type="submit" className={btnSmall} loading={saving === "personal"} loadingLabel="Guardando..." disabled={saving !== null || !name.trim()}>
                Guardar
              </LoadingButton>
            </div>
          </form>
        </div>
      </Modal>

      <ConfirmDialog
        open={doomed !== null}
        title={doomed?.ofCatalog ? "Eliminar el predeterminado del catálogo" : "Eliminar conjunto de filtros"}
        description={
          doomed?.ofCatalog
            ? "Dejará de aplicarse al abrir el catálogo para todas las personas. Los registros no cambian."
            : `Se eliminará «${doomed?.label ?? ""}» de tus conjuntos. Los registros no cambian.`
        }
        confirmLabel="Eliminar"
        loading={deleting}
        loadingLabel="Eliminando..."
        onConfirm={() => void remove()}
        onCancel={() => setDoomed(null)}
      />
    </>
  );
}
