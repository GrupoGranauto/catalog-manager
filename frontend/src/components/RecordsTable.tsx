"use client";

import { Archive, History, Pencil, SearchX, TriangleAlert } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import ColumnHeaderFilter, { type SortDirection } from "@/components/ColumnHeaderFilter";
import InfoHint from "@/components/ui/InfoHint";
import { fieldFunction } from "@/lib/fieldFunction";
import ReferenceStatusBadge from "@/components/ReferenceStatusBadge";
import SavedFilters from "@/components/SavedFilters";
import { formatInstant } from "@/lib/hermosillo";
import { referenceCellOf } from "@/lib/referenceFields";
import DeleteRecordButton from "@/components/DeleteRecordButton";
import RecordStatusButton from "@/components/RecordStatusButton";
import EntityHistoryDrawer from "@/components/EntityHistoryDrawer";
import { type EntityActionKind } from "@/components/EntityActionDialog";
import RecordThumbnail from "@/components/RecordThumbnail";
import VendorStatusToggle from "@/components/VendorStatusToggle";
import { useRecordsView } from "@/components/RecordsViewProvider";
import Badge from "@/components/ui/Badge";
import LoadingOverlay from "@/components/ui/LoadingOverlay";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import FilterBar from "@/components/ui/FilterBar";
import RowActionsMenu, { RowActionButtons, RowMenuItem, RowMenuSeparator } from "@/components/ui/RowActionsMenu";
import SegmentedControl from "@/components/ui/SegmentedControl";
import TableFooter from "@/components/ui/TableFooter";
import {
  tableClass,
  tbodyClass,
  tdClass,
  thStickyClass,
  trClass,
} from "@/components/ui/table";
import { useRefreshAndWait } from "@/lib/useGuardedAction";
import { RELOAD_TIMEOUT_MS, isVisibleDataStale, markVisibleDataFailed, markVisibleDataFresh, markVisibleDataPending } from "@/lib/visibleData";
import { useRole } from "@/components/Can";
import {
  LIST_SCOPE_LABELS,
  VERSION_STATUS_LABELS,
  VERSION_STATUS_TONES,
  entityLabel,
  entityRowOf,
  listScopeOptions,
  listVigenciaParam,
  rowStatus,
  rowVigenciaText,
  todayHermosillo,
  isInactiveRecord,
  recordStateParam,
  RECORD_STATES,
  RECORD_STATE_LABELS,
  type ListScope,
  type RecordState,
} from "@/lib/catalogVigencia";
import { authFetch } from "@/lib/authFetch";
import { filterChipLabel, isFilterActive, type ColumnFilter } from "@/lib/columnFilters";
import { cellAlignClass, headerAlignClass } from "@/lib/tableAlign";
import { EditRecordLink, useOpenRecordEdit } from "@/components/RecordEditDialog";
import { RESTORE_PARAM, saveListContext, takeListContext, type ListContext } from "@/lib/listContext";
import { canDeleteRecords, canEditRecords, canManageCatalog, canViewHistory, hasRecordActions } from "@/lib/uiPermissions";
import type { CatalogField } from "@/services/catalogSchema";
import type { RecordsResponse } from "@/services/records";
import { btnRowPrimary } from "@/components/ui/buttons";
import { userDetail } from "@/lib/friendlyMessages";

interface RecordsTableProps {
  organizationId: string;
  catalogId: string;
  fields: CatalogField[];
  // Primera página (sin búsqueda ni filtros) que ya trae el servidor al cargar.
  initialRecords: Record<string, unknown>[];
  initialTotal: number;
  pageSize: number;
  hasEstadoFields: boolean;
  // Catalogo con historial por vigencia (`modo_vigencia = historico`, nunca inferido): la lista muestra el estado actual por omision, con acciones de historial en lugar de eliminar.
  historic?: boolean;
  // Normal con «conservar bajas»: filtro Activos / Inactivos / Todos, «Dar de baja» y «Reactivar» en lugar de eliminar.
  retains?: boolean;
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
  record,
}: {
  field: CatalogField;
  value: unknown;
  record?: Record<string, unknown>;
}) {
  // CAT-LOOKUP: campo REFERENCIA. Se muestra la presentacion (el nombre) y la llave debajo; si la referencia no es valida, un estado textual. El detalle sale de `_referencias` (lo arma el servidor).
  if (field.es_referencia) {
    const cell = referenceCellOf(record, field.nombre_campo);
    const key = value === null || value === undefined ? "" : String(value);

    if (cell === null || cell.estado === "VACIA" || key === "") {
      return <span className="text-muted/60">-</span>;
    }

    return (
      <span className="flex max-w-[20rem] flex-col gap-0.5" data-tooltip={key}>
        {cell.estado === "OK" ? (
          <>
            <span className="truncate">{cell.presentacion ?? key}</span>
            <span className="truncate text-xs text-muted">{key}</span>
          </>
        ) : (
          <>
            <span className="truncate">{key}</span>
            <ReferenceStatusBadge state={cell.estado} />
          </>
        )}
      </span>
    );
  }

  if (value === null || value === undefined || value === "") {
    return <span className="text-muted/60">-</span>;
  }

  if (field.tipo.toUpperCase() === "BOOL") {
    const on = Boolean(value);

    if (fieldFunction(field) === "estatus") {
      return <Badge tone={on ? "success" : "danger"}>{on ? "Activo" : "Baja"}</Badge>;
    }

    return <Badge tone={on ? "success" : "neutral"}>{on ? "Sí" : "No"}</Badge>;
  }

  // MOT-03: un TIMESTAMP es un instante y se ve en hora de Hermosillo; DATE y DATETIME son civiles y se muestran tal cual.
  const text = field.tipo.toUpperCase() === "TIMESTAMP" ? formatInstant(value) : String(value);

  return (
    <span className="block max-w-[20rem] truncate" data-tooltip={text}>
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
  historic = false,
  retains = false,
}: RecordsTableProps) {
  const { search, setSearch, filters, setFilters, recordState, setRecordState, listScope, setListScope } = useRecordsView();
  const estadoParam = recordStateParam(retains, recordState);
  const showState = estadoParam !== null;
  const scrollRef = useRef<HTMLDivElement>(null);

  // Rol efectivo (sesion del backend): VIEWER es solo lectura, asi que no recibe controles que modifiquen registros ni la columna ACCIONES vacia.
  // El backend vuelve a autorizar cada peticion.
  const role = useRole(organizationId);
  const showEdit = canEditRecords(role);
  const showDelete = canDeleteRecords(role);
  const showActions = hasRecordActions(role);
  const canManage = canManageCatalog(role);
  const seesHistory = canViewHistory(role);

  // Historico: panel de historial de una entidad (el alcance de la lista se comparte con Exportar).
  const [drawer, setDrawer] = useState<{ entityId: string; label: string; action: EntityActionKind | null } | null>(null);
  const router = useRouter();
  const refreshFromServer = useRefreshAndWait();
  const today = todayHermosillo();
  const businessFields = fields.filter((field) => !field.calculado && field.tipo.toUpperCase() !== "IMAGEN");
  const keyFieldNames = fields.filter((field) => field.clave_negocio === true).map((field) => field.nombre_campo);

  function applyFilter(fieldName: string, next: ColumnFilter | null) {
    const rest = filters.filter((f) => f.field !== fieldName);

    // CAT-LOOKUP: el filtro de un campo REFERENCIA actua sobre la presentacion.
    const isReference = fields.find((item) => item.nombre_campo === fieldName)?.es_referencia === true;

    setFilters(next ? [...rest, isReference ? { ...next, by: "presentacion" as const } : next] : rest);
  }

  const activeFilters = useMemo(
    () => filters.filter(isFilterActive),
    [filters]
  );
  const activeFilterCount = activeFilters.length;
  // Orden por una columna, a peticion de la persona; sin el, mas recientes primero.
  const [sort, setSort] = useState<{ field: string; direction: SortDirection } | null>(null);

  // A-09: búsqueda, filtros y paginación los ejecuta el servidor (BigQuery). La
  // búsqueda se envía una vez que el usuario deja de escribir.
  const debouncedSearch = useDebouncedValue(search.trim(), SEARCH_DEBOUNCE_MS);
  const hasView = Boolean(debouncedSearch) || activeFilterCount > 0;

  // La página pedida solo vale para la búsqueda y los filtros con los que se
  // eligió: si cambian, se vuelve a la página 1.
  const viewKey = `${debouncedSearch}\u0000${JSON.stringify(activeFilters)}${listScope === "actual" ? "" : `\u0000${listScope}`}${estadoParam ? `\u0000${estadoParam}` : ""}${sort ? `\u0000${sort.field} ${sort.direction}` : ""}`;
  const defaultViewKey = `\u0000${JSON.stringify([])}`;
  const [pageState, setPageState] = useState({ page: 1, key: viewKey });
  const currentPage = pageState.key === viewKey ? pageState.page : 1;

  const [view, setView] = useState({
    records: initialRecords,
    total: initialTotal,
    totalUnfiltered: initialTotal,
  });
  const [loading, setLoading] = useState(false);
  // Pagina cuyos datos se ven ahora (para recuperar la posicion al volver de «Nuevo registro»).
  const [loadedPage, setLoadedPage] = useState(1);
  const pendingRestore = useRef<ListContext | null>(null);
  const pendingScroll = useRef<{ page: number; scrollY: number } | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Los datos iniciales del servidor valen mientras no se cambie de vista. Tras
  // editar o borrar (router.refresh()) llegan datos nuevos: si se sigue en la
  // vista inicial se usan; si no, se vuelve a pedir la vista actual.
  const usingInitial = useRef(true);
  const firstRender = useRef(true);
  const [refreshToken, setRefreshToken] = useState(0);
  // OPS-04: cada lectura del servidor abre una generacion; solo una peticion iniciada en la ultima puede dar por actualizadas las filas.
  const generation = useRef(0);
  const retried = useRef(false);

  useEffect(() => () => markVisibleDataFresh(catalogId), [catalogId]);

  // Las filas visibles son anteriores a un cambio: se bloquean sus acciones y se vuelve a pedir la vista actual.
  const readAgain = useCallback(() => {
    generation.current += 1;
    retried.current = false;
    markVisibleDataPending(catalogId);
    setRefreshToken((token) => token + 1);
  }, [catalogId, setRefreshToken]);

  // Si la recarga del servidor no responde a tiempo, la tabla lee sus filas por su cuenta. Solo lecturas: la escritura no se repite.
  const refreshAndWait = useCallback(async () => {
    if (!(await refreshFromServer())) {
      usingInitial.current = false;
      readAgain();
    }
  }, [refreshFromServer, readAgain]);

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
      markVisibleDataFresh(catalogId);
    } else {
      readAgain();
    }
  }, [catalogId, initialRecords, initialTotal, readAgain]);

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
    const startedAt = generation.current;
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

    const vigenciaParam = listVigenciaParam(historic, listScope);

    if (vigenciaParam) {
      params.set("vigencia", vigenciaParam);
    }

    if (estadoParam) {
      params.set("estado", estadoParam);
    }

    if (sort) {
      params.set("orden", sort.field);
      params.set("direccion", sort.direction);
    }

    setLoading(true);
    setError(null);

    let finished = false;

    const fail = (message: string) => {
      finished = true;

      if (startedAt !== generation.current) {
        return;                                                      // ya viene otra lectura, posterior al ultimo cambio
      }

      // Un reintento automatico de la lectura posterior a un cambio; si tambien falla, las filas quedan atrasadas.
      if (isVisibleDataStale(catalogId) && !retried.current) {
        retried.current = true;
        setRefreshToken((token) => token + 1);

        return;
      }

      markVisibleDataFailed(catalogId);
      setError(message);
      setLoading(false);
    };

    // Solo se acota la lectura que tiene acciones esperando; despues del limite su respuesta ya no cuenta.
    const deadline = isVisibleDataStale(catalogId)
      ? setTimeout(() => {
          fail("La lista no respondió a tiempo. Busca, filtra, cambia de página o recarga la página para volver a leerla.");
          controller.abort();
        }, RELOAD_TIMEOUT_MS)
      : undefined;

    authFetch(
      `${API_URL}/catalogs/${encodeURIComponent(catalogId)}/records?${params.toString()}`,
      { signal: controller.signal }
    )
      .then(async (response) => {
        if (!response.ok) {
          const body = await response.json().catch(() => ({}));

          throw new Error(userDetail(body.detail, "No se pudieron cargar los registros"));
        }

        return (await response.json()) as RecordsResponse;
      })
      .then((result) => {
        if (finished) {
          return;
        }

        clearTimeout(deadline);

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
        setLoadedPage(currentPage);
        setLoading(false);

        if (startedAt === generation.current) {
          markVisibleDataFresh(catalogId);
        }
      })
      .catch((err: unknown) => {
        if (finished || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }

        clearTimeout(deadline);
        fail(err instanceof Error ? err.message : "Ocurrió un error inesperado");
      });

    return () => {
      finished = true;
      clearTimeout(deadline);
      controller.abort();
    };
    // activeFilters y debouncedSearch ya están representados por viewKey.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalogId, pageSize, currentPage, viewKey, refreshToken, historic, listScope, estadoParam]);

  // Volver de «Nuevo registro» (`?restaurar=1`): se recupera la pagina y la posicion que tenia la lista. Los filtros y la busqueda los restaura el ultimo filtro usado; la pagina solo vale con la misma vista.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);

    if (params.get(RESTORE_PARAM) !== "1") {
      return;
    }

    pendingRestore.current = takeListContext(window.sessionStorage, catalogId);
    params.delete(RESTORE_PARAM);
    window.history.replaceState(window.history.state, "", `${window.location.pathname}${params.size > 0 ? `?${params.toString()}` : ""}${window.location.hash}`);
  }, [catalogId]);

  useEffect(() => {
    const context = pendingRestore.current;

    if (context && context.viewKey === viewKey) {
      pendingRestore.current = null;
      pendingScroll.current = { page: context.page, scrollY: context.scrollY };

      if (context.page > 1) {
        setPageState({ page: context.page, key: viewKey });
      }
    }
  }, [viewKey]);

  useEffect(() => {
    const target = pendingScroll.current;

    if (target && !loading && loadedPage === target.page) {
      pendingScroll.current = null;
      window.scrollTo({ top: target.scrollY });
    }
  }, [loading, loadedPage]);

  // La pagina y la vista actuales quedan guardadas para el caso de salir a «Nuevo registro».
  useEffect(() => {
    saveListContext(window.sessionStorage, catalogId, { page: currentPage, viewKey });
  }, [catalogId, currentPage, viewKey]);

  // La foto abre cada registro: los campos de imagen van como primeras columnas.
  const columns = [...fields.filter((field) => field.tipo.toUpperCase() === "IMAGEN"), ...fields.filter((field) => field.tipo.toUpperCase() !== "IMAGEN")];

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
      {/* Barra de filtros compartida (búsqueda con limpiar, alcance en históricos, chips de filtros activos y «Limpiar filtros»). Las acciones principales (Exportar, Nuevo registro) viven en el PageHeader. */}
      <div className="border-b border-line bg-table-head px-4 py-3">
        <FilterBar
          ariaLabel="Búsqueda y filtros de los registros"
          search={{ value: search, onChange: setSearch, placeholder: "Buscar en todos los campos...", label: "Buscar en todos los campos" }}
          filters={
            historic ? (
              <SegmentedControl<ListScope>
                ariaLabel="Qué mostrar"
                value={listScope}
                onChange={setListScope}
                options={listScopeOptions(seesHistory).map((scope) => ({ value: scope, label: LIST_SCOPE_LABELS[scope] }))}
              />
            ) : retains ? (
              <SegmentedControl<RecordState>
                ariaLabel="Estado de los registros"
                value={recordState}
                onChange={setRecordState}
                options={RECORD_STATES.map((state) => ({ value: state, label: RECORD_STATE_LABELS[state] }))}
              />
            ) : undefined
          }
          chips={activeFilters.map((filter) => {
            const column = fields.find((field) => field.nombre_campo === filter.field);

            return {
              id: filter.field,
              label: filterChipLabel(filter, column?.etiqueta ?? filter.field, column?.tipo ?? "STRING"),
              onRemove: () => setFilters(filters.filter((item) => item.field !== filter.field)),
            };
          })}
          onClearAll={() => setFilters([])}
          actions={<SavedFilters organizationId={organizationId} catalogId={catalogId} fields={fields} retains={retains} />}
        />
      </div>

      {error && (
        <p
          role="alert"
          className="border-b border-line bg-danger-soft px-4 py-2 text-sm text-danger"
        >
          {error}
        </p>
      )}

      {/* Busqueda, filtros, paginacion y recarga: loader institucional mientras la solicitud real esta en curso (el contenido sigue visible debajo). */}
      <LoadingOverlay active={loading} label="Cargando registros…">
      <div
        ref={scrollRef}
        aria-busy={loading}
        className={`relative max-h-[65vh] overflow-auto transition-opacity ${
          loading ? "opacity-60" : ""
        }`}
      >
        <table className={tableClass} aria-label="Registros del catálogo">
          <thead>
            <tr>
              {columns.map((field) => (
                <th key={field.campo_id} scope="col" className={`${thStickyClass} ${headerAlignClass(field.tipo)}`.trim()}>
                  {field.etiqueta}

                  {field.descripcion && <InfoHint text={field.descripcion} />}

                  {/* Campo calculado: valor de solo lectura que sale de la vista; filtra y ordena como cualquier columna (lo ejecuta el backend). */}
                  {field.calculado && <CalculatedBadge compact />}

                  {field.tipo.toUpperCase() !== "IMAGEN" && (
                    <ColumnHeaderFilter
                      estado={estadoParam}
                      vigencia={listVigenciaParam(historic, listScope)}
                      column={field}
                      catalogId={catalogId}
                      filter={filters.find(
                        (f) => f.field === field.nombre_campo
                      )}
                      onApply={(next) => applyFilter(field.nombre_campo, next)}
                      sort={sort?.field === field.nombre_campo ? sort.direction : null}
                      onSort={(direction) => setSort(direction && { field: field.nombre_campo, direction })}
                    />
                  )}
                </th>
              ))}

              {historic && (
                <>
                  <th scope="col" className={thStickyClass}>Versión</th>
                  <th scope="col" className={thStickyClass}>Vigencia</th>
                  <th scope="col" className={thStickyClass}>Estado</th>
                  <th scope="col" className={thStickyClass}>Historial</th>
                </>
              )}

              {showState && <th scope="col" className={thStickyClass}>Estado</th>}

              {showActions && <th scope="col" className={thStickyClass}>Acciones</th>}
            </tr>
          </thead>

          <tbody className={tbodyClass}>
            {pageRecords.length === 0 && !loading && (
              <tr>
                <td colSpan={fields.length + (showState ? 1 : 0) + (showActions ? 1 : 0)} className="px-4 py-12">
                  <div className="flex flex-col items-center text-center">
                    <span className="flex h-12 w-12 items-center justify-center rounded-full bg-primary-soft text-primary">
                      {error ? <TriangleAlert className="h-6 w-6" aria-hidden="true" /> : <SearchX className="h-6 w-6" aria-hidden="true" />}
                    </span>

                    {/* Tres casos distintos: la consulta falló (el detalle va arriba), la búsqueda o los filtros no dejan nada, o la vista no tiene registros. */}
                    <p className="mt-3 text-sm font-semibold text-ink">
                      {error ? "No se pudieron cargar los registros" : hasView ? "Sin resultados" : "No hay registros en esta vista"}
                    </p>

                    {!error && hasView && (
                      <p className="mt-1 text-sm text-muted">
                        No hay registros que cumplan la búsqueda y los filtros
                        elegidos.
                      </p>
                    )}

                    {hasView && (
                      <button
                        type="button"
                        onClick={() => {
                          setFilters([]);
                          setSearch("");
                        }}
                        className="mt-3 text-sm font-medium text-primary underline-offset-2 hover:underline"
                      >
                        Limpiar filtros
                      </button>
                    )}
                  </div>
                </td>

                {historic && <td colSpan={4} />}
              </tr>
            )}

            {pageRecords.map((record, index) => {
              const registroId = String(record["registro_id"]);
              // Sin un `registro_id` real la fila no tiene identidad: no se ofrecen acciones que la muten (no se inventa un identificador).
              const hasIdentity = typeof record["registro_id"] === "string" && record["registro_id"].trim() !== "";

              const inactive = retains && isInactiveRecord(record);
              // Una sola acción va como botón visible; con dos (estatus y baja o eliminar), en el menú.
              const StateActions = showEdit && hasEstadoFields && showDelete ? RowActionsMenu : RowActionButtons;

              return (
                <tr key={hasIdentity ? registroId : index} className={trClass}>
                  {columns.map((field, fieldIndex) => {
                    const value = record[field.nombre_campo];
                    const fieldType = field.tipo.toUpperCase();

                    return (
                      <td
                        key={field.campo_id}
                        className={`${fieldIndex === 0 ? `${tdClass} font-medium` : tdClass} ${cellAlignClass(field.tipo)}`.trim()}
                      >
                        {fieldType === "IMAGEN" ? (
                          <RecordThumbnail
                            catalogId={catalogId}
                            registroId={registroId}
                            fieldName={field.nombre_campo}
                            filename={typeof value === "string" ? value : ""}
                          />
                        ) : (
                          <CellValue field={field} value={value} record={record} />
                        )}
                      </td>
                    );
                  })}

                  {historic && (
                    <HistoricCells
                      record={record}
                      today={today}
                      label={entityLabel(record, keyFieldNames)}
                      openLabel={seesHistory ? "Ver historial" : "Ver vigencia"}
                      onOpen={(entityId, label) => setDrawer({ entityId, label, action: null })}
                    />
                  )}

                  {showState && (
                    <td className={tdClass}>
                      <Badge tone={inactive ? "neutral" : "success"}>{inactive ? "Inactivo" : "Activo"}</Badge>
                    </td>
                  )}

                  {showActions && (
                  <td className={tdClass}>
                    {historic ? (
                      <HistoricRowActions
                        organizationId={organizationId}
                        catalogId={catalogId}
                        record={record}
                        label={entityLabel(record, keyFieldNames)}
                        canWrite={showEdit}
                        canCorrectClosed={canManage}
                        scope={listScope}
                        status={rowStatus(record, today)}
                        onOpen={(entityId, label, action) => setDrawer({ entityId, label, action })}
                      />
                    ) : (
                    <div className="flex items-center justify-end gap-2">
                      {/* Acción directa: Editar. El resto (cambio de estatus y eliminar, destructiva y al final) va en el menú ⋮ de la fila. */}
                      {showEdit && !inactive && (
                        <EditRecordLink
                          href={`/organizations/${organizationId}/catalogs/${catalogId}/records/${registroId}/edit`}
                          registroId={registroId}
                          label={entityLabel(record, keyFieldNames)}
                          title={`Editar ${entityLabel(record, keyFieldNames)}`}
                          aria-label={`Editar ${entityLabel(record, keyFieldNames)}`}
                          className={btnRowPrimary}
                        >
                          <Pencil className="h-4 w-4" aria-hidden="true" />
                          <span className="hidden lg:inline">Editar</span>
                        </EditRecordLink>
                      )}

                      {/* Un registro dado de baja solo se reactiva (administradores). */}
                      {hasIdentity && inactive && canManage && (
                        <RowActionButtons label={`Acciones de ${entityLabel(record, keyFieldNames)}`}>
                          <RecordStatusButton catalogId={catalogId} registroId={registroId} mode="reactivate" refreshAndWait={refreshAndWait} />
                        </RowActionButtons>
                      )}

                      {hasIdentity && !inactive && ((showEdit && hasEstadoFields) || showDelete) && (
                        <StateActions label={`Acciones de ${entityLabel(record, keyFieldNames)}`}>
                          {showEdit && hasEstadoFields && (
                            <VendorStatusToggle
                              catalogId={catalogId}
                              registroId={registroId}
                              refreshAndWait={refreshAndWait}
                              estatus={Boolean(record["ESTATUS"])}
                              fechaBaja={
                                record["FECHA_BAJA"]
                                  ? String(record["FECHA_BAJA"])
                                  : null
                              }
                              asMenuItem
                            />
                          )}

                          {showEdit && hasEstadoFields && showDelete && <RowMenuSeparator />}

                          {/* Con «conservar bajas» no se elimina: se da de baja. */}
                          {showDelete && retains && <RecordStatusButton catalogId={catalogId} registroId={registroId} mode="deactivate" refreshAndWait={refreshAndWait} />}

                          {showDelete && !retains && (
                            <DeleteRecordButton
                              catalogId={catalogId}
                              registroId={registroId}
                              refreshAndWait={refreshAndWait}
                              asMenuItem
                            />
                          )}
                        </StateActions>
                      )}
                    </div>
                    )}
                  </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      </LoadingOverlay>

      <TableFooter
        page={currentPage}
        pageSize={pageSize}
        total={view.total}
        shown={pageRecords.length}
        singular="registro"
        plural="registros"
        format={formatCount}
        summary={
          view.total === 0 ? (
            <>
              0 registros coinciden · {formatCount(view.totalUnfiltered)} en total
            </>
          ) : hasView ? (
            <>
              {formatCount(firstShown)}–{formatCount(lastShown)} de {formatCount(view.total)} registros filtrados ·{" "}
              {formatCount(view.totalUnfiltered)} en total
            </>
          ) : undefined
        }
        onPageChange={goToPage}
      />

      {historic && drawer && (
        <EntityHistoryDrawer
          key={`${drawer.entityId}:${drawer.action ?? "none"}`}
          open
          organizationId={organizationId}
          catalogId={catalogId}
          entityId={drawer.entityId}
          entityLabel={drawer.label}
          fields={businessFields}
          canWrite={showEdit}
          canCorrectClosed={canManage}
          initialAction={drawer.action}
          onClose={() => setDrawer(null)}
          onChanged={() => {
            setRefreshToken((token) => token + 1);
            router.refresh();
          }}
        />
      )}
    </div>
  );
}

// Columnas de vigencia de una fila (Version / Vigencia / Estado). El estado va en TEXTO, no solo en color. `_vigencia_hasta` es exclusiva: se muestra como fecha de baja (hasta - 1 dia).
function HistoricCells({ record, today, label, openLabel, onOpen }: { record: Record<string, unknown>; today: string; label: string; openLabel: string; onOpen: (entityId: string, label: string) => void }) {
  const status = rowStatus(record, today);
  const dates = rowVigenciaText(record);
  const { version, entidadId } = entityRowOf(record);

  return (
    <>
      <td className={tdClass}>{version ?? "—"}</td>
      <td className={tdClass}>
        <span className="block whitespace-nowrap">Desde {dates.desde}</span>
        <span className="block whitespace-nowrap text-xs text-muted">{dates.baja ? `Fecha de baja: ${dates.baja}` : "Sin fecha de baja"}</span>
      </td>
      <td className={tdClass}>{status ? <Badge tone={VERSION_STATUS_TONES[status]}>{VERSION_STATUS_LABELS[status]}</Badge> : "—"}</td>
      <td className={tdClass}>
        {entidadId && (
          <button
            type="button"
            onClick={() => onOpen(entidadId, label)}
            aria-label={`${openLabel} de ${label}`}
            className={btnRowPrimary}
          >
            <History className="h-4 w-4" aria-hidden="true" />
            {openLabel}
          </button>
        )}
      </td>
    </>
  );
}

// Acciones de una fila de un catalogo historico: ver historial, nueva vigencia, dar de baja y corregir. NUNCA eliminar (la baja conserva el historial). Las operaciones de cambio se ofrecen sobre
// la vigencia en vigor (estado actual); en «todas las versiones» se entra por el historial.
function HistoricRowActions({
  organizationId,
  catalogId,
  record,
  label,
  canWrite,
  canCorrectClosed,
  scope,
  status,
  onOpen,
}: {
  organizationId: string;
  catalogId: string;
  record: Record<string, unknown>;
  label: string;
  canWrite: boolean;
  canCorrectClosed: boolean;
  scope: ListScope;
  status: ReturnType<typeof rowStatus>;
  onOpen: (entityId: string, label: string, action: EntityActionKind | null) => void;
}) {
  const { entidadId, registroId } = entityRowOf(record);
  const quick = canWrite && scope === "actual" && status === "vigente";
  const canCorrect = Boolean(canWrite && (status !== "cerrada" || canCorrectClosed) && registroId);
  const correctHref = `/organizations/${organizationId}/catalogs/${catalogId}/records/${registroId}/edit`;
  const small = btnRowPrimary;
  const openEdit = useOpenRecordEdit();
  const router = useRouter();

  // Una acción directa: «Nueva vigencia» (acción rápida) o, sin ella, «Corregir». El resto va en el menú ⋮: Corregir y, al final, «Dar de baja» (cierra la vigencia).
  const MoreActions = canCorrect ? RowActionsMenu : RowActionButtons;

  return (
    <div className="flex items-center gap-2">
      {entidadId && quick ? (
        <button type="button" onClick={() => onOpen(entidadId, label, "version")} className={small} aria-label={`Nueva vigencia de ${label}`}>
          <span>Nueva vigencia</span>
        </button>
      ) : (
        canCorrect && (
          <EditRecordLink
            href={correctHref}
            registroId={registroId}
            label={label}
            title="Corregir campos que no generan nueva vigencia"
            aria-label={`Corregir ${label}`}
            className={small}
          >
            <Pencil className="h-4 w-4" aria-hidden="true" />
            <span className="hidden lg:inline">Corregir</span>
          </EditRecordLink>
        )
      )}

      {entidadId && quick && (
        <MoreActions label={`Acciones de ${label}`}>
          {canCorrect && (
            <RowMenuItem onSelect={() => (openEdit ? openEdit(registroId, label) : router.push(correctHref))}>
              <Pencil className="h-4 w-4 shrink-0" aria-hidden="true" />
              Corregir
            </RowMenuItem>
          )}

          {canCorrect && <RowMenuSeparator />}

          <RowMenuItem icon={Archive} danger onSelect={() => onOpen(entidadId, label, "close")}>
            Dar de baja
          </RowMenuItem>
        </MoreActions>
      )}
    </div>
  );
}
