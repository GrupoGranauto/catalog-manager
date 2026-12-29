"use client";

import { Archive, Building2, CircleCheck, Clock, FolderOpen, Library, TableProperties, TriangleAlert, UserX, Users } from "lucide-react";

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
  const emptyOrganizations = overview.organizaciones.filter((item) => item.catalogos === 0).length;   // sin ningún catálogo activo
  const requests = admin ? (admin.solicitudes.catalogos === null || admin.solicitudes.usuarios === null ? null : admin.solicitudes.catalogos + admin.solicitudes.usuarios) : null;
  const hasGap = totals.registros === null || (admin !== undefined && [admin.usuarios.activos, admin.usuarios.inactivos, admin.solicitudes.catalogos, admin.solicitudes.usuarios, admin.errores.total].includes(null));

  return (
    <div className="space-y-3">
      <section aria-label="Indicadores generales" className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5">
        <StatCard label="Organizaciones" icon={Building2} value={totals.organizaciones} tone="primary" href={generalIndicatorHref("activos", isSuper)} />
        <StatCard label="Catálogos disponibles" icon={Library} value={totals.catalogos_disponibles} tone="primary" href={generalIndicatorHref("disponibles", isSuper)} />
        <StatCard label="Catálogos activos" icon={CircleCheck} value={totals.catalogos_activos} tone="success" href={generalIndicatorHref("activos", isSuper)} />
        <StatCard label="Registros activos y vigentes" icon={TableProperties} value={totals.registros} href={generalIndicatorHref("registros", isSuper)} />
        <StatCard label="Organizaciones sin catálogos" icon={FolderOpen} value={emptyOrganizations} href={generalIndicatorHref("activos", isSuper)} />

        {admin && (
          <>
            <StatCard label="Catálogos inactivos" icon={Archive} value={admin.catalogos_inactivos} href={generalIndicatorHref("inactivos", isSuper)} />
            <StatCard label="Usuarios activos" icon={Users} value={admin.usuarios.activos} tone="success" href={generalIndicatorHref("usuariosActivos", isSuper)} />
            <StatCard label="Usuarios inactivos" icon={UserX} value={admin.usuarios.inactivos} href={generalIndicatorHref("usuariosInactivos", isSuper)} />
            <StatCard label="Solicitudes de eliminación" icon={Clock} value={requests} tone={requests ? "warning" : "neutral"} href={generalIndicatorHref("solicitudes", isSuper)} />
            <StatCard label={`Errores operativos (${admin.errores.dias} días)`} icon={TriangleAlert} value={admin.errores.total} tone={admin.errores.total ? "danger" : "neutral"} href={generalIndicatorHref("errores", isSuper)} />
          </>
        )}
      </section>

      {hasGap && <p className="text-xs text-muted">Algunos indicadores no están disponibles en este momento y no se muestran como cero.</p>}
    </div>
  );
}
