import { Library, ServerCrash, Star } from "lucide-react";
import Link from "next/link";

import DashboardCatalogCard from "@/components/dashboard/DashboardCatalogCard";
import RefreshControl from "@/components/dashboard/RefreshControl";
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
import { getDashboard } from "@/services/dashboard";
import type { DashboardOverview } from "@/types/dashboard";

interface DashboardPageProps {
  params: Promise<{ organizationId: string }>;
}

// Inicio de la organizacion: indicadores compactos segun el rol efectivo (el backend entrega solo lo que corresponde) y acceso rapido a favoritos y frecuentes. Sin graficas ni consultas analiticas.
export default async function DashboardPage({ params }: DashboardPageProps) {
  const { organizationId } = await params;

  let overview: DashboardOverview;

  try {
    overview = await getDashboard(organizationId);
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
  const catalogsHref = `/organizations/${organizationId}`;
  const isSuper = overview.rol === "SUPER_ADMIN";
  const link = (key: Parameters<typeof indicatorHref>[0]) => indicatorHref(key, organizationId, isSuper);
  const hasGap = totals.registros === null || (admin !== undefined && [admin.usuarios.activos, admin.usuarios.inactivos, admin.solicitudes.catalogos, admin.solicitudes.usuarios, admin.errores.total].includes(null));
  const requests = admin ? (admin.solicitudes.catalogos === null || admin.solicitudes.usuarios === null ? null : admin.solicitudes.catalogos + admin.solicitudes.usuarios) : null;

  return (
    <PageContainer>
      <PageHeader
        title="Inicio"
        description="Resumen de tu organización y acceso rápido a tus catálogos."
        actions={
          <Link href={catalogsHref} className={btnSecondary}>
            <Library className="h-4 w-4" aria-hidden="true" />
            Ver todos los catálogos
          </Link>
        }
      />

      <RefreshControl path={`/organizations/${encodeURIComponent(organizationId)}/dashboard`} updatedAt={overview.actualizado} />

      <section aria-label="Indicadores" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Catálogos disponibles" value={totals.catalogos_disponibles} tone="primary" href={link("disponibles")} />
        <StatCard label="Catálogos activos" value={totals.catalogos_activos} tone="success" href={link("activos")} />
        <StatCard label="Registros activos y vigentes" value={totals.registros} href={link("registros")} />

        {admin && (
          <>
            <StatCard label="Catálogos inactivos" value={admin.catalogos_inactivos} href={link("inactivos")} />
            <StatCard label="Usuarios activos" value={admin.usuarios.activos} tone="success" href={link("usuariosActivos")} />
            <StatCard label="Usuarios inactivos" value={admin.usuarios.inactivos} href={link("usuariosInactivos")} />
            <StatCard label="Solicitudes de eliminación" value={requests} tone={requests ? "warning" : "neutral"} href={link("solicitudes")} />
            <StatCard label={`Errores operativos (${admin.errores.dias} días)`} value={admin.errores.total} tone={admin.errores.total ? "danger" : "neutral"} href={link("errores")} />
          </>
        )}
      </section>

      <SectionCard
        layout="stack"
        title="Tus catálogos"
        description="Favoritos y catálogos que más usas."
      >
        {overview.favoritos.length === 0 && frequent.length === 0 ? (
          <Card padded={false}>
            <EmptyState
              icon={Star}
              title="Todavía no tienes catálogos fijados"
              description={
                overview.favoritos_disponibles
                  ? "Marca un catálogo con la estrella en el listado y aparecerá aquí. Los que más uses también se mostrarán automáticamente."
                  : "Los favoritos todavía no están disponibles. Mientras tanto, abre cualquier catálogo desde el listado."
              }
            />
          </Card>
        ) : (
          <div className="space-y-5">
            {overview.favoritos.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-sm font-semibold text-secondary">Favoritos</h3>

                <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                  {overview.favoritos.map((card) => (
                    <DashboardCatalogCard key={card.catalogo_id} organizationId={organizationId} card={card} favorite favoritesAvailable={overview.favoritos_disponibles} />
                  ))}
                </ul>
              </div>
            )}

            {frequent.length > 0 && (
              <div className="space-y-2">
                <h3 className="text-sm font-semibold text-secondary">Frecuentes</h3>

                <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                  {frequent.map((card) => (
                    <DashboardCatalogCard key={card.catalogo_id} organizationId={organizationId} card={card} favorite={false} favoritesAvailable={overview.favoritos_disponibles} />
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </SectionCard>

      <div className={`grid gap-6 ${admin ? "xl:grid-cols-2" : ""}`}>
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
