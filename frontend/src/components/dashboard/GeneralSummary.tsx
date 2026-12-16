"use client";

import RefreshControl from "@/components/dashboard/RefreshControl";
import StatCard from "@/components/ui/StatCard";
import { useAuth } from "@/context/AuthContext";
import { generalIndicatorHref } from "@/lib/dashboard";
import type { GeneralOverview } from "@/types/dashboard";

// Indicadores consolidados de todas las organizaciones autorizadas. Todos los roles ven organizaciones, catálogos y registros activos y vigentes; el bloque administrativo solo llega a ADMIN y SUPER_ADMIN
// (el backend lo entrega o no). Cada indicador enlaza solo a una sección a la que el rol puede entrar; el detalle por organización está en su resumen.
export default function GeneralSummary({ overview }: { overview: GeneralOverview }) {
  const { appUser } = useAuth();
  const isSuper = appUser?.is_super_admin === true;
  const { indicadores: totals, administracion: admin } = overview;
  const requests = admin ? (admin.solicitudes.catalogos === null || admin.solicitudes.usuarios === null ? null : admin.solicitudes.catalogos + admin.solicitudes.usuarios) : null;
  const hasGap = totals.registros === null || (admin !== undefined && [admin.usuarios.activos, admin.usuarios.inactivos, admin.solicitudes.catalogos, admin.solicitudes.usuarios, admin.errores.total].includes(null));

  return (
    <div className="space-y-3">
      <RefreshControl path="/dashboard/overview" updatedAt={overview.actualizado} />

      <section aria-label="Indicadores generales" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Organizaciones" value={totals.organizaciones} tone="primary" href={generalIndicatorHref("activos", isSuper)} />
        <StatCard label="Catálogos disponibles" value={totals.catalogos_disponibles} tone="primary" href={generalIndicatorHref("disponibles", isSuper)} />
        <StatCard label="Catálogos activos" value={totals.catalogos_activos} tone="success" href={generalIndicatorHref("activos", isSuper)} />
        <StatCard label="Registros activos y vigentes" value={totals.registros} href={generalIndicatorHref("registros", isSuper)} />

        {admin && (
          <>
            <StatCard label="Catálogos inactivos" value={admin.catalogos_inactivos} href={generalIndicatorHref("inactivos", isSuper)} />
            <StatCard label="Usuarios activos" value={admin.usuarios.activos} tone="success" href={generalIndicatorHref("usuariosActivos", isSuper)} />
            <StatCard label="Usuarios inactivos" value={admin.usuarios.inactivos} href={generalIndicatorHref("usuariosInactivos", isSuper)} />
            <StatCard label="Solicitudes de eliminación" value={requests} tone={requests ? "warning" : "neutral"} href={generalIndicatorHref("solicitudes", isSuper)} />
            <StatCard label={`Errores operativos (${admin.errores.dias} días)`} value={admin.errores.total} tone={admin.errores.total ? "danger" : "neutral"} href={generalIndicatorHref("errores", isSuper)} />
          </>
        )}
      </section>

      {hasGap && <p className="text-xs text-muted">Algunos indicadores no están disponibles en este momento y no se muestran como cero.</p>}
    </div>
  );
}
