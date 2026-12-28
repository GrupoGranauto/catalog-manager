"use client";

import { Bookmark, RotateCcw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { useRole } from "@/components/Can";
import { useRecordsView } from "@/components/RecordsViewProvider";
import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import ButtonGroup from "@/components/ui/ButtonGroup";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import Modal from "@/components/ui/Modal";
import { btnIconDanger, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { useAuth } from "@/context/AuthContext";
import { authFetch } from "@/lib/authFetch";
import { RECORD_STATE_LABELS } from "@/lib/catalogVigencia";
import { filterChipLabel, isFilterActive } from "@/lib/columnFilters";
import {
  LAST_VIEW_BEAT_MS,
  LAST_VIEW_SERVER_BEAT_MS,
  LAST_VIEW_SYNC_MS,
  browserStorage,
  clearLastView,
  lastViewKey,
  ownsSession,
  pickLastView,
  readLastView,
  serverAcceptsView,
  writeLastView,
  type ServerView,
} from "@/lib/lastView";
import { applicableView, currentDefinition, defaultSet, isUntouched, type SavedSet, type SavedSetsResponse, type ViewDefinition } from "@/lib/savedFilters";
import { canManageCatalog } from "@/lib/uiPermissions";
import type { CatalogField } from "@/services/catalogSchema";
import { userDetail } from "@/lib/friendlyMessages";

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
    throw new Error(userDetail(body?.detail, failure));
  }

  return body as SavedSetsResponse;
}

// La copia del servidor es una preferencia: cualquier fallo (sin tabla, sin red) deja la copia local.
async function readServerView(base: string): Promise<ServerView | null> {
  try {
    const response = await authFetch(`${base}/last-view`);

    return response.ok ? ((await response.json()) as ServerView) : null;
  } catch {
    return null;
  }
}

function writeServerView(base: string, definition: ViewDefinition): void {
  authFetch(`${base}/last-view`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ definition }),
    keepalive: true,
  }).catch(() => undefined);
}

// Tambien recuerda el ultimo filtro de cada persona en este catalogo (una hora sin usarlo) y ofrece «Restablecer», limitado a este catalogo.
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

  const { appUser, getUid } = useAuth();
  const viewKey = appUser ? lastViewKey(appUser.usuario_id, organizationId, catalogId) : null;
  // Catalogo cuya vista inicial ya se resolvio: hasta entonces no se guarda nada (se pisaria lo recordado).
  const [readyKey, setReadyKey] = useState<string | null>(null);
  const ready = viewKey !== null && readyKey === viewKey;
  const dataRef = useRef<SavedSetsResponse | null>(null);
  // Cuenta de Firebase con la que se abrio esta vista: solo ella puede guardarla en el servidor.
  const ownerRef = useRef<string | null>(null);
  // El servidor confirmo que guarda la vista (su tabla existe). Sin confirmacion no se le envia nada.
  const serverViewRef = useRef(false);

  // Al abrir el catalogo: se leen los conjuntos y se aplica el ultimo filtro (si no paso una hora) o el predeterminado, salvo que la persona ya haya tocado la vista.
  useEffect(() => {
    if (viewKey === null) {
      return;
    }

    let cancelled = false;
    ownerRef.current = getUid();

    Promise.all([requestSets(`${base}/filter-sets`).catch(() => null), readServerView(base)])
      .then(([result, server]) => {
        if (cancelled) {
          return;
        }

        serverViewRef.current = serverAcceptsView(server);
        dataRef.current = result;
        setData(result);

        const last = pickLastView(readLastView(browserStorage(), viewKey), server);
        const definition = last.state === "fresh" ? last.definition : defaultSet(result)?.definition;

        if (definition && isUntouched(viewRef.current)) {
          applyRef.current(definition);
        }

        setReadyKey(viewKey);
      });

    return () => {
      cancelled = true;
    };
  }, [base, viewKey, getUid]);

  // Cada cambio y cada minuto con la pestana visible renuevan el plazo; al volver despues de una hora se recupera lo usado en otro equipo o se aplican los predeterminados.
  useEffect(() => {
    if (!ready || viewKey === null) {
      return;
    }

    let sentAt = Date.now();
    const definition = () => {
      const current = viewRef.current;
      return currentDefinition({ ...current, filters: current.filters.filter(isFilterActive) }, retains);
    };
    const remember = () => writeLastView(browserStorage(), viewKey, definition());
    const publish = () => {
      sentAt = Date.now();

      if (serverViewRef.current && ownsSession(ownerRef.current, getUid())) {
        writeServerView(base, definition());
      }
    };
    const beat = () => {
      if (document.visibilityState !== "visible") {
        return;
      }

      remember();

      if (Date.now() - sentAt >= LAST_VIEW_SERVER_BEAT_MS) {
        publish();
      }
    };
    const onVisibility = () => {
      if (document.visibilityState !== "visible") {
        remember();
        publish();
        return;
      }

      if (readLastView(browserStorage(), viewKey).state !== "expired") {
        remember();
        return;
      }

      void readServerView(base).then((server) => {
        serverViewRef.current = serverAcceptsView(server);
        const last = pickLastView({ state: "expired" }, server);
        applyRef.current(last.state === "fresh" ? last.definition : (defaultSet(dataRef.current)?.definition ?? { search: "", filters: [] }));
      });
    };

    const timer = window.setInterval(beat, LAST_VIEW_BEAT_MS);
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);

      if (document.visibilityState === "visible") {
        remember();
        publish();
      }
    };
  }, [ready, base, viewKey, retains, getUid]);

  useEffect(() => {
    if (!ready || viewKey === null || document.visibilityState !== "visible") {
      return;
    }

    const definition = currentDefinition({ search, filters: filters.filter(isFilterActive), recordState }, retains);
    writeLastView(browserStorage(), viewKey, definition);
    const timer = window.setTimeout(() => {
      if (serverViewRef.current && ownsSession(ownerRef.current, getUid())) {
        writeServerView(base, definition);
      }
    }, LAST_VIEW_SYNC_MS);

    return () => window.clearTimeout(timer);
  }, [ready, base, viewKey, retains, search, filters, recordState, getUid]);

  useEffect(() => {
    dataRef.current = data;
  }, [data]);

  const preset = applicableView(defaultSet(data)?.definition ?? { search: "", filters: [] }, fieldNames.split(" "), retains);
  const changedFromDefault =
    JSON.stringify(currentDefinition({ search, filters: filters.filter(isFilterActive), recordState }, retains)) !==
    JSON.stringify(currentDefinition(preset, retains));

  function reset() {
    if (viewKey !== null) {
      clearLastView(browserStorage(), viewKey);
    }

    choose(defaultSet(data)?.definition ?? { search: "", filters: [] });
  }

  const resetButton = ready && changedFromDefault && (
    <button type="button" onClick={reset} aria-label="Restablecer los filtros de este catálogo" className={`${btnSecondary} ${btnSmall}`} data-reset-view>
      <RotateCcw className="h-4 w-4" aria-hidden="true" />
      Restablecer
    </button>
  );

  if (!data?.available) {
    return resetButton || null;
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
      {resetButton}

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

      <Modal open={open} busy={saving !== null || deleting} title="Filtros guardados" description="Aplica un conjunto o guarda la vista actual. Tus conjuntos solo los ves tú." onClose={() => setOpen(false)}>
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
                      <button type="button" onClick={() => setDoomed({ set, label, ofCatalog })} aria-label={`Eliminar ${label}`} data-tooltip="Eliminar" className={btnIconDanger}>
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
              <input id="saved_filter_name" type="text" value={name} disabled={saving !== null} maxLength={60} onChange={(event) => setName(event.target.value)} className={inputClass} />
            </FormField>

            <label className="flex items-center gap-2 text-sm text-ink">
              <input type="checkbox" checked={asDefault} disabled={saving !== null} onChange={(event) => setAsDefault(event.target.checked)} className="h-4 w-4 rounded border-line accent-primary" />
              Usar como mi predeterminado
            </label>

            {notice && (
              <Alert tone={notice.tone} role={notice.tone === "success" ? "status" : "alert"}>
                {notice.text}
              </Alert>
            )}

            <ButtonGroup>
              {canManage && (
                <LoadingButton variant="secondary" className={btnSmall} loading={saving === "catalog"} loadingLabel="Guardando..." disabled={saving !== null} onClick={() => void save("catalog")}>
                  Fijar como predeterminado del catálogo
                </LoadingButton>
              )}
              <LoadingButton type="submit" className={btnSmall} loading={saving === "personal"} loadingLabel="Guardando..." disabled={saving !== null || !name.trim()}>
                Guardar
              </LoadingButton>
            </ButtonGroup>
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
