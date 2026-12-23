"use client";

import { ChevronRight, Pencil, SearchX } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import SuperAdminOnly from "@/components/SuperAdminOnly";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import FilterBar from "@/components/ui/FilterBar";
import OrganizationLogo from "@/components/OrganizationLogo";
import OrgAvatar from "@/components/ui/OrgAvatar";
import RowActionsMenu, { RowMenuLink } from "@/components/ui/RowActionsMenu";
import { btnRowPrimary } from "@/components/ui/buttons";
import { formatCount } from "@/lib/dashboard";
import { organizationHome } from "@/lib/navigation";
import { lastOrganizationFirst } from "@/lib/profile";
import { useMyProfile } from "@/lib/useMyProfile";
import type { Organization } from "@/types/organization";

// Organizaciones autorizadas como tarjetas (la página nunca desborda): logotipo, nombre, catálogos y registros autorizados (si llegaron del resumen general) y acceso directo a su resumen.
// El resto (Editar, solo SUPER_ADMIN) va en el menú ⋮ de la tarjeta.
export default function OrganizationsGrid({
  organizations,
  stats: statsById,
}: {
  organizations: Organization[];
  // Catálogos y registros que la persona puede ver por organización (resumen general); sin ellos la tarjeta solo muestra identidad y acceso.
  stats?: Record<string, { catalogos: number; registros: number | null }>;
}) {
  const [search, setSearch] = useState("");
  // La ultima organizacion utilizada se muestra primero y marcada; nunca se entra sola.
  const lastId = useMyProfile()?.ultima_organizacion_id;

  const term = search.trim().toLowerCase();

  const visible = lastOrganizationFirst(
    term
      ? organizations.filter((org) =>
          [org.nombre, org.codigo].some((value) =>
            (value ?? "").toLowerCase().includes(term)
          )
        )
      : organizations,
    lastId
  );

  // El código y el proyecto son metadata administrativa: solo se dibujan si el backend los envió (SUPER_ADMIN / ADMIN de esa organización).
  const showProject = organizations.some((organization) => organization.proyecto_bigquery !== undefined);
  const showCode = organizations.some((organization) => organization.codigo !== undefined);

  return (
    <div className="space-y-4">
      <FilterBar
        ariaLabel="Buscar organizaciones"
        search={{ value: search, onChange: setSearch, placeholder: "Buscar organización...", label: "Buscar organización" }}
        summary={
          visible.length === organizations.length
            ? `${organizations.length} ${organizations.length === 1 ? "organización" : "organizaciones"}`
            : `${visible.length} de ${organizations.length} organizaciones`
        }
      />

      {visible.length === 0 ? (
        <Card padded={false}>
          <EmptyState
            icon={SearchX}
            title={
              organizations.length === 0
                ? "Todavía no hay organizaciones"
                : "Sin resultados"
            }
            description={
              organizations.length === 0
                ? "Aquí aparecerán las organizaciones a las que tienes acceso."
                : "Ninguna organización coincide con tu búsqueda."
            }
            action={
              organizations.length > 0 ? (
                <button
                  type="button"
                  onClick={() => setSearch("")}
                  className="text-sm font-medium text-primary underline-offset-2 hover:underline"
                >
                  Limpiar búsqueda
                </button>
              ) : undefined
            }
          />
        </Card>
      ) : (
        <ul id="organizaciones" aria-label="Organizaciones" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {visible.map((organization) => {
            const stats = statsById?.[organization.organizacion_id];

            return (
              <li key={organization.organizacion_id}>
                <Card className="flex h-full flex-col gap-4">
                  <div className="flex items-start justify-between gap-3">
                    <Link href={organizationHome(organization.organizacion_id)} className="group flex min-w-0 items-center gap-3" aria-label={`Abrir ${organization.nombre}`}>
                      <OrganizationLogo
                        organizationId={organization.organizacion_id}
                        organizationName={organization.nombre}
                        hasLogo={organization.tiene_logo}
                        variant="header"
                        fallback={<OrgAvatar organization={organization} size="lg" />}
                      />

                      <span className="min-w-0">
                        <span className="block truncate font-medium text-ink group-hover:text-primary">{organization.nombre}</span>

                        {showCode && organization.codigo && <span className="block truncate text-xs text-muted">{organization.codigo}</span>}

                        {showProject && organization.proyecto_bigquery && <span className="block max-w-[14rem] truncate text-xs text-muted" data-tooltip={organization.proyecto_bigquery}>{organization.proyecto_bigquery}</span>}

                        {organization.organizacion_id === lastId && <Badge tone="primary">Última usada</Badge>}
                      </span>
                    </Link>

                    <SuperAdminOnly>
                      <RowActionsMenu label={`Acciones de ${organization.nombre}`}>
                        <RowMenuLink href={`/organizations/${organization.organizacion_id}/edit`} icon={Pencil}>
                          Editar
                        </RowMenuLink>
                      </RowActionsMenu>
                    </SuperAdminOnly>
                  </div>

                  {stats && (
                    <dl className="grid grid-cols-2 gap-3 text-sm">
                      <div>
                        <dt className="text-xs text-secondary">Catálogos</dt>
                        <dd className="font-semibold tabular-nums text-ink">{formatCount(stats.catalogos)}</dd>
                      </div>

                      <div>
                        <dt className="text-xs text-secondary">Registros autorizados</dt>
                        <dd className="font-semibold tabular-nums text-ink">{formatCount(stats.registros)}</dd>
                      </div>
                    </dl>
                  )}

                  <div className="mt-auto flex justify-end">
                    <Link href={organizationHome(organization.organizacion_id)} aria-label={`Abrir ${organization.nombre}`} className={btnRowPrimary}>
                      Abrir
                      <ChevronRight className="h-4 w-4" aria-hidden="true" />
                    </Link>
                  </div>
                </Card>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
