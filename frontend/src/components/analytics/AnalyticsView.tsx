"use client";

import { useEffect, useState } from "react";

import ChartCard from "@/components/analytics/ChartCard";
import { BarList, ChartPatterns, ColumnChart, Legend, StackedBars, type Series } from "@/components/analytics/Charts";
import { useRole } from "@/components/Can";
import Alert from "@/components/ui/Alert";
import Card from "@/components/ui/Card";
import SegmentedControl from "@/components/ui/SegmentedControl";
import { authFetch } from "@/lib/authFetch";
import { analyticsQuery, categoryLabel, actionLabel, customRangeProblem, DEFAULT_PERIOD, PERIOD_OPTIONS, roleLabel, todayInZone, dayLabel, type PeriodKind } from "@/lib/dashboard";
import { friendlyFromResponse, MSG_NETWORK } from "@/lib/friendlyMessages";
import type { Analytics } from "@/types/dashboard";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

const RECORD_SERIES: readonly Series[] = [
  { key: "altas", label: "Altas", tone: "primary" },
  { key: "importaciones", label: "Importaciones", tone: "accent" },
  { key: "cambios", label: "Cambios", tone: "info" },
  { key: "bajas", label: "Bajas", tone: "warning" },
];

const ADMIN_SERIES: readonly Series[] = [{ key: "total", label: "Acciones", tone: "primary" }];
const ERROR_SERIES: readonly Series[] = [{ key: "total", label: "Errores", tone: "danger" }];
const USER_SERIES: readonly Series[] = [
  { key: "activos", label: "Activos", tone: "primary" },
  { key: "inactivos", label: "Inactivos", tone: "muted" },
];

const MAX_DISTRIBUTION = 15;

// Analisis y estadisticas: UNA lectura por periodo (el backend solo ejecuta las consultas temporales para ADMIN y SUPER_ADMIN). El periodo no cambia la distribucion de registros.
export default function AnalyticsView({ organizationId, initialPeriod = DEFAULT_PERIOD }: { organizationId: string; initialPeriod?: PeriodKind }) {
  const role = useRole(organizationId);
  const [kind, setKind] = useState<PeriodKind>(initialPeriod);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [data, setData] = useState<Analytics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const today = todayInZone();
  const problem = kind === "custom" ? customRangeProblem(start, end, today) : null;
  const query = problem === null ? analyticsQuery(kind, start, end) : null;
  const showPeriods = data ? data.tiene_metricas_temporales : role === "ADMIN" || role === "SUPER_ADMIN";

  useEffect(() => {
    if (query === null) {
      return;
    }

    const controller = new AbortController();

    // Pedir datos al cambiar el periodo es la sincronizacion con un sistema externo; el estado de carga se fija antes de la peticion.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setLoading(true);

    authFetch(`${API_URL}/organizations/${encodeURIComponent(organizationId)}/analytics?${query}`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(await friendlyFromResponse(response, "No se pudieron cargar las estadísticas."));
        }

        setData((await response.json()) as Analytics);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (failure instanceof DOMException && failure.name === "AbortError") {
          return;
        }

        setError(failure instanceof Error && failure.message ? failure.message : MSG_NETWORK);
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [organizationId, query]);

  const admin = data?.administracion;
  const distribution = data?.distribucion_registros ?? [];

  return (
    <div className="space-y-6" aria-busy={loading}>
      {showPeriods && (
        <Card className="space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <span id="analytics-period-label" className="text-sm font-medium text-ink">
              Periodo
            </span>

            <SegmentedControl value={kind} onChange={setKind} options={PERIOD_OPTIONS} ariaLabelledBy="analytics-period-label" />

            {kind === "custom" && (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <label className="flex items-center gap-1.5 text-secondary">
                  Desde
                  <input type="date" value={start} max={today} onChange={(event) => setStart(event.target.value)} className="rounded-md border border-line-strong bg-surface px-2 py-1 text-ink" />
                </label>

                <label className="flex items-center gap-1.5 text-secondary">
                  Hasta
                  <input type="date" value={end} max={today} onChange={(event) => setEnd(event.target.value)} className="rounded-md border border-line-strong bg-surface px-2 py-1 text-ink" />
                </label>
              </div>
            )}
          </div>

          <p className="text-xs text-muted">
            {data ? `Del ${dayLabel(data.periodo.desde)} al ${dayLabel(data.periodo.hasta)}. ` : ""}El periodo aplica a la actividad; la distribución de registros siempre es la actual.
          </p>

          {problem && (
            <p role="alert" className="text-sm text-danger">
              {problem}
            </p>
          )}
        </Card>
      )}

      {error && <Alert tone="danger">{error}</Alert>}

      {!data && loading && !error && <p className="text-sm text-muted">Cargando estadísticas…</p>}

      {data && (
        <>
          <ChartPatterns />

          <ChartCard title="Registros por catálogo" description="Total de registros de los catálogos a los que tienes acceso.">
            {distribution.length === 0 ? (
              <p className="text-sm text-muted">No hay catálogos con datos para mostrar.</p>
            ) : (
              <>
                <BarList caption="Registros por catálogo" items={distribution.slice(0, MAX_DISTRIBUTION).map((item) => ({ key: item.catalogo_id, label: item.nombre, value: item.registros }))} />

                {distribution.length > MAX_DISTRIBUTION && <p className="mt-3 text-xs text-muted">Se muestran los {MAX_DISTRIBUTION} catálogos con más registros.</p>}
              </>
            )}
          </ChartCard>

          {admin && (
            <>
              <ChartCard title="Actividad de registros" description="Altas, cambios, bajas e importaciones por día.">
                <div className="space-y-3">
                  <Legend series={RECORD_SERIES} />
                  <ColumnChart caption="Actividad de registros por día" series={RECORD_SERIES} days={admin.actividad_registros.map((day) => ({ dia: day.dia, values: { altas: day.altas, cambios: day.cambios, bajas: day.bajas, importaciones: day.importaciones } }))} />
                </div>
              </ChartCard>

              <ChartCard title="Distribución de usuarios" description="Usuarios activos e inactivos por rol.">
                <div className="space-y-3">
                  <Legend series={USER_SERIES} />
                  <StackedBars caption="Usuarios por rol" series={USER_SERIES} rows={admin.usuarios.map((item) => ({ key: item.rol, label: roleLabel(item.rol), values: { activos: item.activos, inactivos: item.inactivos } }))} />
                </div>
              </ChartCard>

              <ChartCard title="Actividad administrativa" description="Accesos, catálogos, campos y configuración.">
                <div className="space-y-5">
                  <ColumnChart caption="Actividad administrativa por día" series={ADMIN_SERIES} days={admin.actividad_administrativa.por_dia.map((day) => ({ dia: day.dia, values: { total: day.total } }))} />
                  <BarList caption="Actividad administrativa por categoría" items={admin.actividad_administrativa.por_categoria.map((item) => ({ key: item.categoria, label: categoryLabel(item.categoria), value: item.total }))} />
                </div>
              </ChartCard>

              <ChartCard title="Errores operativos" description="Operaciones que terminaron con error.">
                {/* Sin errores en todo el periodo no se dibuja una grafica vacia: basta el mensaje. */}
                {admin.errores.por_accion.length === 0 && admin.errores.por_dia.every((day) => day.total === 0) ? (
                  <p className="text-sm text-muted">No hubo errores en este periodo.</p>
                ) : (
                  <div className="space-y-5">
                    <ColumnChart caption="Errores operativos por día" series={ERROR_SERIES} days={admin.errores.por_dia.map((day) => ({ dia: day.dia, values: { total: day.total } }))} />

                    <BarList tone="danger" caption="Errores por tipo de operación" items={admin.errores.por_accion.map((item) => ({ key: item.accion, label: actionLabel(item.accion), value: item.total }))} />
                  </div>
                )}
              </ChartCard>
            </>
          )}
        </>
      )}
    </div>
  );
}
