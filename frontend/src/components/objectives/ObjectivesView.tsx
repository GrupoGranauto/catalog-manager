"use client";

import { PencilLine, Plus, Settings, Target } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import ObjectivesTable from "@/components/objectives/ObjectivesTable";
import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import FormField, { inputClass } from "@/components/ui/FormField";
import SegmentedControl from "@/components/ui/SegmentedControl";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import { numClass, tableClass, tbodyClass, tdClass, tdWrapClass, thClass, trClass } from "@/components/ui/table";
import { useAuth } from "@/context/AuthContext";
import { objectivePlansApi, PlanApiError, type HistoryRow, type ObjectivePlansPort } from "@/lib/objectivePlanApi";
import { type PlanDetail } from "@/lib/objectivePlans";
import { buildTable, defaultPeriod, displayValue, matches, memberOptions, periodStatus, planActions, snapshotLabel, sortPeriods, type ViewCell } from "@/lib/objectiveView";
import { canManageCatalog, effectiveRole } from "@/lib/uiPermissions";

interface ObjectivesViewProps {
  organizationId: string;
  organizationName: string;
  plans: readonly { plan_id: string; nombre: string }[];
  port?: Pick<ObjectivePlansPort, "detail" | "block" | "history">;
}

type Mode = "vigentes" | "historial";
type Loaded<T> = { key: string; data?: T; error?: string };
type Data = { cells: ViewCell[]; history: HistoryRow[]; total: number };

const failure = (error: unknown) =>
  error instanceof PlanApiError && error.status === 403 ? "No tienes permiso para consultar estos objetivos." : error instanceof Error ? error.message : "No se pudieron cargar los objetivos.";

// La respuesta se guarda con la clave de lo pedido: al cambiar de plan o periodo nunca se muestra la anterior como si fuera la nueva.
function useLoaded<T>(key: string, load: () => Promise<T>): Loaded<T> | null {
  const [state, setState] = useState<Loaded<T> | null>(null);

  useEffect(() => {
    if (!key) return;

    let live = true;

    load().then(
      (data) => live && setState({ key, data }),
      (error) => live && setState({ key, error: failure(error) }),
    );

    return () => {
      live = false;
    };
    // `load` depende solo de `key`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  return state?.key === key ? state : null;
}

const localToday = () => new Date().toLocaleDateString("en-CA");

interface Selection { planId: string; period: string; block: string; filters: string[] }

// Al volver de la pantalla del plan se conserva lo elegido (solo en memoria, por organizacion).
const remembered = new Map<string, Selection>();

// UX-OBJETIVOS: consulta de solo lectura de lo publicado. No captura, no aprueba ni publica, y nunca muestra borradores.
export default function ObjectivesView({ organizationId, organizationName, plans, port = objectivePlansApi }: ObjectivesViewProps) {
  const { appUser } = useAuth();
  const role = appUser ? effectiveRole(appUser, organizationId) : null;
  const canViewHistory = role === "ADMIN" || role === "SUPER_ADMIN";

  const [selection, setSelection] = useState<Selection>(() => remembered.get(organizationId) ?? { planId: "", period: "", block: "", filters: [] });
  const select = (change: Partial<Selection>) => {
    const next = { ...selection, ...change };

    remembered.set(organizationId, next);
    setSelection(next);
  };
  const planId = plans.some((plan) => plan.plan_id === selection.planId) ? selection.planId : (plans[0]?.plan_id ?? "");
  const planName = plans.find((plan) => plan.plan_id === planId)?.nombre ?? "";
  const selectPlan = (id: string) => select({ planId: id, period: "", block: "", filters: [] });
  const { period: periodChoice, block: blockChoice, filters } = selection;
  const [mode, setMode] = useState<Mode>("vigentes");

  const detail = useLoaded<PlanDetail>(planId, () => port.detail(planId));
  const configuration = detail?.data?.configuracion;
  const periods = sortPeriods(configuration?.periods ?? []);
  const periodKey = periods.some((item) => item.key === periodChoice) ? periodChoice : defaultPeriod(periods, localToday());
  const blockKey = configuration?.blocks.some((item) => item.key === blockChoice) ? blockChoice : (configuration?.blocks[0]?.key ?? "");
  const view: Mode = canViewHistory ? mode : "vigentes";

  const data = useLoaded<Data>(periodKey && blockKey ? JSON.stringify([planId, periodKey, blockKey, view]) : "", async () => {
    if (view === "historial") {
      const history = await port.history(planId, periodKey, blockKey);

      return { cells: [], history: history.versiones, total: history.total };
    }

    const block = await port.block(planId, periodKey, blockKey);
    const cells = block.published.map((cell) => ({
      members: cell.key.members, memberLabels: cell.member_labels ?? [], indicator: cell.key.indicator, indicatorLabel: cell.indicator_label ?? null, value: cell.value,
    }));

    return { cells, history: [], total: cells.length };
  });

  const period = periods.find((item) => item.key === periodKey);
  const dimensions = configuration?.dimensions ?? [];
  const historyCells: ViewCell[] = (data?.data?.history ?? []).map((row) => ({
    members: row.miembro_2 === null ? [row.miembro_1] : [row.miembro_1, row.miembro_2],
    memberLabels: [snapshotLabel(row.instantanea_1), snapshotLabel(row.instantanea_2)],
    indicator: row.indicador, indicatorLabel: row.indicador_nombre ?? null, value: row.valor,
  }));
  const cells = view === "historial" ? historyCells : (data?.data?.cells ?? []);
  const table = configuration ? buildTable(configuration, blockKey, cells) : { columns: [], rows: [] };
  const active = dimensions.map((_, index) => (memberOptions(table.rows, index).some((option) => option.key === filters[index]) ? filters[index] : ""));
  const rows = table.rows.filter((row) => matches(row.members, active));
  const error = detail?.error ?? data?.error;

  if (plans.length === 0) {
    return <Card><EmptyState icon={Target} title="No hay planes de objetivos disponibles." /></Card>;
  }

  const published = (row: HistoryRow) => new Date(row.fecha_publicacion).toLocaleString("es-MX", { timeZone: configuration?.calendar_timezone, dateStyle: "medium", timeStyle: "short" });

  const today = localToday();
  const status = period ? periodStatus(period, today) : null;
  const actions = planActions(detail?.data?.capacidades ?? []);
  const planHref = `/organizations/${organizationId}/objective-plans/${encodeURIComponent(planId)}`;

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold text-ink">Objetivos de {organizationName}</h2>
        {canManageCatalog(role) && (
          <Link href={`/organizations/${organizationId}/objective-plans/new`} className={`${btnSecondary} ${btnSmall}`}>
            <Plus className="h-4 w-4" aria-hidden="true" />
            Nuevo plan
          </Link>
        )}
      </div>

      <div className="grid gap-4 lg:grid-cols-[15rem_minmax(0,1fr)] lg:items-start">
        <Card padded={false} className="hidden p-2 lg:block">
          <ul aria-label="Planes" className="space-y-1">
            {plans.map((plan) => (
              <li key={plan.plan_id}>
                <button
                  type="button"
                  aria-current={plan.plan_id === planId ? "true" : undefined}
                  onClick={() => selectPlan(plan.plan_id)}
                  className={`w-full rounded-md px-3 py-2 text-left text-sm break-words transition-colors duration-100 ${plan.plan_id === planId ? "bg-primary-soft font-semibold text-primary" : "text-ink hover:bg-hover"}`}
                >
                  {plan.nombre}
                </button>
              </li>
            ))}
          </ul>
        </Card>

        <div className="min-w-0 space-y-4">
          <Card className="space-y-3">
            <div className="lg:hidden">
              <FormField label="Plan" htmlFor="objectives-plan">
                <select id="objectives-plan" className={inputClass} value={planId} onChange={(event) => selectPlan(event.target.value)}>
                  {plans.map((plan) => <option key={plan.plan_id} value={plan.plan_id}>{plan.nombre}</option>)}
                </select>
              </FormField>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="hidden text-base font-semibold text-ink lg:block">{planName}</h3>
                {status && <Badge tone={status === "Cerrado" ? "warning" : "info"}>{status}</Badge>}
                {view === "vigentes" && data?.data && <Badge tone={data.data.cells.length ? "success" : "neutral"}>{data.data.cells.length ? "Publicado" : "Sin publicar"}</Badge>}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {actions.open && (
                  <Link href={planHref} className={`${btnSecondary} ${btnSmall}`}>
                    <PencilLine className="h-4 w-4" aria-hidden="true" />
                    {actions.open}
                  </Link>
                )}
                {actions.configure && (
                  <Link href={`${planHref}?vista=configuracion`} className={`${btnSecondary} ${btnSmall}`}>
                    <Settings className="h-4 w-4" aria-hidden="true" />
                    Configurar
                  </Link>
                )}
                {canViewHistory && (
                  <SegmentedControl<Mode> ariaLabel="Versiones" value={mode} onChange={setMode} options={[{ value: "vigentes", label: "Vigentes" }, { value: "historial", label: "Historial" }]} />
                )}
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              <FormField label="Periodo" htmlFor="objectives-period">
                <select id="objectives-period" className={inputClass} value={periodKey} disabled={!configuration} onChange={(event) => select({ planId, period: event.target.value })}>
                  {periods.map((item) => <option key={item.key} value={item.key}>{item.key}</option>)}
                </select>
              </FormField>
              {(configuration?.blocks.length ?? 0) > 1 && (
                <FormField label="Bloque" htmlFor="objectives-block">
                  <select id="objectives-block" className={inputClass} value={blockKey} onChange={(event) => select({ planId, block: event.target.value, filters: [] })}>
                    {configuration?.blocks.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
                  </select>
                </FormField>
              )}
              {dimensions.map((dimension, index) => (
                <FormField key={dimension.key} label={dimension.label} htmlFor={`objectives-${dimension.key}`}>
                  <select
                    id={`objectives-${dimension.key}`}
                    className={inputClass}
                    value={active[index]}
                    onChange={(event) => select({ planId, filters: dimensions.map((_, other) => (other === index ? event.target.value : (active[other] ?? ""))) })}
                  >
                    <option value="">Todos</option>
                    {memberOptions(table.rows, index).map((option) => <option key={option.key} value={option.key}>{option.label}</option>)}
                  </select>
                </FormField>
              ))}
            </div>
            {period && <p className="text-xs text-muted">{`Del ${period.start} al ${period.end}`}</p>}
          </Card>

          {error ? (
            <Alert tone="danger">{error}</Alert>
          ) : !configuration || (periodKey && !data) ? (
            <p role="status" className="text-sm text-muted">Cargando objetivos…</p>
          ) : cells.length === 0 ? (
            <Card><EmptyState icon={Target} title="Sin objetivos publicados en este periodo." /></Card>
          ) : view === "vigentes" ? (
            <ObjectivesTable dimensions={dimensions.map((item) => item.label)} columns={table.columns} rows={rows} filtered={active.some(Boolean)} />
          ) : (
            <Card padded={false} className="overflow-x-auto">
              <table className={tableClass} aria-label="Historial de versiones publicadas">
                <thead>
                  <tr>
                    {dimensions.map((dimension) => <th key={dimension.key} scope="col" className={thClass}>{dimension.label}</th>)}
                    <th scope="col" className={thClass}>Indicador</th>
                    <th scope="col" className={`${thClass} ${numClass}`}>Valor</th>
                    <th scope="col" className={`${thClass} ${numClass}`}>Versión</th>
                    <th scope="col" className={thClass}>Estado</th>
                    <th scope="col" className={thClass}>Publicado</th>
                  </tr>
                </thead>
                <tbody className={tbodyClass}>
                  {(data?.data?.history ?? []).map((row, position) => ({ row, cell: historyCells[position] })).filter(({ cell }) => matches(cell.members, active)).map(({ row, cell }) => (
                    <tr key={`${row.lote_id}-${cell.members.join()}-${row.indicador}-${row.version}`} className={trClass}>
                      {cell.members.map((member, index) => <td key={index} className={tdWrapClass}>{cell.memberLabels[index] ?? member}</td>)}
                      <td className={tdWrapClass}>{table.columns.find((column) => column.key === row.indicador)?.label ?? row.indicador}</td>
                      <td className={`${tdClass} ${numClass}`}>{displayValue(row.valor) ?? "—"}</td>
                      <td className={`${tdClass} ${numClass}`}>{row.version}</td>
                      <td className={tdClass}><Badge tone={row.estado === "ANULADA" ? "warning" : "neutral"}>{row.estado === "ANULADA" ? "Anulada" : "Publicada"}</Badge></td>
                      <td className={tdClass}>{published(row)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {(data?.data?.total ?? 0) > (data?.data?.history.length ?? 0) && <p className="px-4 py-2 text-xs text-muted">Se muestran las {data?.data?.history.length} versiones más recientes de {data?.data?.total}.</p>}
            </Card>
          )}
        </div>
      </div>
    </>
  );
}
