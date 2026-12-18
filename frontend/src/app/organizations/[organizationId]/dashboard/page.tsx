import { Archive, CircleCheck, Clock, Library, ServerCrash, Star, TableProperties, TriangleAlert, UserX, Users } from "lucide-react";
import Link from "next/link";

import CatalogsBox from "@/components/dashboard/CatalogsBox";
import RefreshControl from "@/components/dashboard/RefreshControl";
import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import SectionCard from "@/components/ui/SectionCard";
import StatCard from "@/components/ui/StatCard";
import { btnSecondary } from "@/components/ui/buttons";
import { actionLabel, dateTimeLabel, dedupeFrequent, indicatorHref, operationLabel, outcomeLabel } from "@/lib/dashboard";
import { isRedirectError } from "@/services/api";
import { getCatalogs } from "@/services/catalogs";
import { getDashboard } from "@/services/dashboard";
import type { Catalog } from "@/types/catalog";
import type { DashboardCard, DashboardOverview } from "@/types/dashboard";

interface DashboardPageProps {
  params: Promise<{ organizationId: string }>;
}

// Inicio de la organizacion: indicadores compactos segun el rol efectivo (el backend entrega solo lo que corresponde) y acceso rapido a favoritos y frecuentes. Sin graficas ni consultas analiticas.
export default async function DashboardPage({ params }: DashboardPageProps) {
  const { organizationId } = await params;

  let overview: DashboardOverview;
  let catalogs: Catalog[] | null = null;
  let catalogsTotal = 0;

  try {
    // El recuadro de catalogos usa el listado de siempre (una lectura, en paralelo con el resumen): sin consultas por catalogo. Si el listado falla, el resumen sigue sin el recuadro.
    const [loaded, list] = await Promise.all([
      getDashboard(organizationId),
      getCatalogs(organizationId, true, true).then(
        (data) => ({ data, error: null as unknown }),
        (error: unknown) => ({ data: null, error })
      ),
    ]);

    if (list.error !== null && isRedirectError(list.error)) {
      throw list.error;
    }

    overview = loaded;
    catalogs = list.data?.data ?? null;
    catalogsTotal = list.data?.total ?? catalogs?.length ?? 0;
  } catch (error) {
    if (isRedirectError(error)) {
      throw error;
    }

    return (
      <PageContainer narrow>
        <Card padded={false}>
          <EmptyState
            icon={ServerCrash}
            title="No pudimos cargar el resumen"
            description="Inténtalo de nuevo en unos momentos. Si el problema continúa, avisa a un administrador."
            action={
              <Link href={`/organizations/${organizationId}`} className={btnSecondary}>
                Ver catálogos
              </Link>
            }
          />
        </Card>
      </PageContainer>
    );
  }

  const { indicadores: totals, administracion: admin } = overview;
  const frequent = dedupeFrequent(overview.favoritos, overview.frecuentes);
    const isSuper = overview.rol === "SUPER_ADMIN";
  const link = (key: Parameters<typeof indicatorHref>[0]) => indicatorHref(key, organizationId, isSuper);
  const hasGap = totals.registros === null || (admin !== undefined && [admin.usuarios.activos, admin.usuarios.inactivos, admin.solicitudes.catalogos, admin.solicitudes.usuarios, admin.errores.total].includes(null));
  const requests = admin ? (admin.solicitudes.catalogos === null || admin.solicitudes.usuarios === null ? null : admin.solicitudes.catalogos + admin.solicitudes.usuarios) : null;

  return (
    <PageContainer>
      <PageHeader title="Inicio" description="Resumen de tu organización y acceso rápido a tus catálogos." />

      <RefreshControl path={`/organizations/${encodeURIComponent(organizationId)}/dashboard`} updatedAt={overview.actualizado} />

      <section aria-label="Indicadores" className="grid grid-cols-2 gap-2 sm:grid-cols-[repeat(auto-fit,minmax(12rem,1fr))]">
        <StatCard label="Catálogos disponibles" icon={Library} value={totals.catalogos_disponibles} tone="primary" href={link("disponibles")} />
        <StatCard label="Catálogos activos" icon={CircleCheck} value={totals.catalogos_activos} tone="success" href={link("activos")} />
        <StatCard label="Registros activos y vigentes" icon={TableProperties} value={totals.registros} href={link("registros")} />

        {admin && (
          <>
            <StatCard label="Catálogos inactivos" icon={Archive} value={admin.catalogos_inactivos} href={link("inactivos")} />
            <StatCard label="Usuarios activos" icon={Users} value={admin.usuarios.activos} tone="success" href={link("usuariosActivos")} />
            <StatCard label="Usuarios inactivos" icon={UserX} value={admin.usuarios.inactivos} href={link("usuariosInactivos")} />
            <StatCard label="Solicitudes de eliminación" icon={Clock} value={requests} tone={requests ? "warning" : "neutral"} href={link("solicitudes")} />
            <StatCard label={`Errores operativos (${admin.errores.dias} días)`} icon={TriangleAlert} value={admin.errores.total} tone={admin.errores.total ? "danger" : "neutral"} href={link("errores")} />
          </>
        )}
      </section>

      <section aria-label="Favoritos y frecuentes" className="space-y-2">
        {overview.favoritos.length === 0 && frequent.length === 0 ? (
          <p className="flex items-center gap-2 text-sm text-muted">
            <Star className="h-4 w-4 shrink-0" aria-hidden="true" />
            {overview.favoritos_disponibles
              ? "Marca un catálogo con la estrella y aparecerá aquí; los que más uses también se mostrarán solos."
              : "Los favoritos todavía no están disponibles. Mientras tanto, abre cualquier catálogo desde el listado."}
          </p>
        ) : (
          <>
            {overview.favoritos.length > 0 && <QuickLinks title="Favoritos" organizationId={organizationId} cards={overview.favoritos} favorite />}
            {frequent.length > 0 && <QuickLinks title="Frecuentes" organizationId={organizationId} cards={frequent} favorite={false} />}
          </>
        )}
      </section>

      {catalogs ? (
        <CatalogsBox
          organizationId={organizationId}
          catalogs={catalogs}
          total={catalogsTotal}
          favoriteIds={new Set(overview.favoritos.map((card) => card.catalogo_id))}
          favoritesAvailable={overview.favoritos_disponibles}
        />
      ) : (
        <Alert tone="warning">
          No pudimos cargar el listado de catálogos por ahora.{" "}
          <Link href={`/organizations/${organizationId}`} className="font-medium underline">
            Ver todos los catálogos
          </Link>
        </Alert>
      )}

      <div className={`grid grid-cols-1 gap-4 ${admin ? "xl:grid-cols-2" : ""}`}>
        <SectionCard layout="stack" title="Últimas modificaciones" description="Las cinco más recientes en tus catálogos.">
          {overview.ultimas_modificaciones.length === 0 ? (
            <p className="text-sm text-muted">Todavía no hay modificaciones que mostrar.</p>
          ) : (
            <ul className="divide-y divide-line rounded-lg border border-line bg-surface">
              {overview.ultimas_modificaciones.map((item, index) => (
                <li key={`${item.catalogo_id}-${item.fecha}-${index}`} className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
                  <span className="min-w-0">
                    <Link href={`/organizations/${organizationId}/catalogs/${item.catalogo_id}`} className="block truncate font-medium text-ink hover:text-primary">
                      {item.catalogo}
                    </Link>

                    <span className="block truncate text-xs text-muted">
                      {operationLabel(item.operacion)} · {item.responsable ?? "Responsable no disponible"}
                    </span>
                  </span>

                  <span className="text-xs text-muted">{dateTimeLabel(item.fecha)}</span>
                </li>
              ))}
            </ul>
          )}
        </SectionCard>

        {admin && (
          <SectionCard layout="stack" title="Actividad reciente" description={`Últimos ${admin.errores.dias} días.`}>
            {admin.actividad.length === 0 ? (
              <p className="text-sm text-muted">No hay actividad reciente.</p>
            ) : (
              <ul className="divide-y divide-line rounded-lg border border-line bg-surface">
                {admin.actividad.map((item, index) => (
                  <li key={`${item.accion}-${item.fecha}-${index}`} className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
                    <span className="min-w-0">
                      <span className="block truncate text-sm text-ink">{actionLabel(item.accion)}</span>

                      <span className="block truncate text-xs text-muted">
                        {[item.catalogo, item.usuario].filter(Boolean).join(" · ") || "—"} · {dateTimeLabel(item.fecha)}
                      </span>
                    </span>

                    {item.resultado === "FAILURE" && <Badge tone="danger">{outcomeLabel(item.resultado)}</Badge>}
                  </li>
                ))}
              </ul>
            )}
          </SectionCard>
        )}
      </div>

      {hasGap && <p className="text-xs text-muted">Algunos indicadores no están disponibles en este momento y no se muestran como cero.</p>}
    </PageContainer>
  );
}

// Favoritos o frecuentes en una sola fila de enlaces (hasta cinco cada uno): abren el catalogo. Fijar o quitar un favorito se hace con la estrella del recuadro de catalogos o del listado.
function QuickLinks({ title, organizationId, cards, favorite }: { title: string; organizationId: string; cards: DashboardCard[]; favorite: boolean }) {
  const Icon = favorite ? Star : Clock;

  return (
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="text-sm font-semibold text-secondary">{title}</h2>

      <ul className="flex flex-wrap gap-2">
        {cards.map((card) => (
          <li key={card.catalogo_id}>
            <Link
              href={`/organizations/${organizationId}/catalogs/${card.catalogo_id}`}
              title={card.disponible ? undefined : "Catálogo no disponible por ahora"}
              className="inline-flex max-w-64 items-center gap-1.5 rounded-full border border-line bg-surface px-3 py-1 text-sm text-ink transition-colors hover:border-primary-soft-border hover:bg-primary-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            >
              <Icon className={`h-3.5 w-3.5 shrink-0 ${favorite ? "fill-current text-warning" : "text-muted"}`} aria-hidden="true" />
              <span className="truncate">{card.nombre}</span>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
