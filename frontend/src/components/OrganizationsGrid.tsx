"use client";

import { ChevronRight, Pencil, SearchX } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import SuperAdminOnly from "@/components/SuperAdminOnly";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import FilterBar from "@/components/ui/FilterBar";
import OrgAvatar from "@/components/ui/OrgAvatar";
import RowActionsMenu, { RowMenuLink } from "@/components/ui/RowActionsMenu";
import { btnRowPrimary } from "@/components/ui/buttons";
import {
  tableClass,
  tbodyClass,
  tdMutedClass,
  tdWrapClass,
  theadClass,
  thClass,
  trClass,
} from "@/components/ui/table";
import { lastOrganizationFirst } from "@/lib/profile";
import { useMyProfile } from "@/lib/useMyProfile";
import type { Organization } from "@/types/organization";

// Listado de organizaciones: tabla desde 768 px y, por debajo, una tarjeta por organización (AI DS DataTable: < 768 px la fila pasa a card; la página nunca desborda). Acción directa: Abrir;
// el resto (Editar, solo SUPER_ADMIN) va en el menú ⋮ de la fila.
export default function OrganizationsGrid({
  organizations,
}: {
  organizations: Organization[];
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

  // El código y el proyecto son metadata administrativa: las columnas solo existen si el backend los envió (SUPER_ADMIN / ADMIN de esa organización).
  const showCode = organizations.some((organization) => organization.codigo !== undefined);
  const showProject = organizations.some((organization) => organization.proyecto_bigquery !== undefined);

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
        <Card padded={false} className="overflow-hidden">
          {/* Móvil (< 768 px): tarjetas, sin scroll horizontal. */}
          <ul className="divide-y divide-line md:hidden">
            {visible.map((organization) => (
              <li key={organization.organizacion_id} className="flex items-center gap-3 p-4">
                <Link
                  href={`/organizations/${organization.organizacion_id}`}
                  className="group flex min-w-0 flex-1 items-center gap-3"
                >
                  <OrgAvatar organization={organization} />

                  <span className="min-w-0">
                    <span className="block truncate font-medium text-ink group-hover:text-primary">
                      {organization.nombre}
                    </span>

                    {showCode && organization.codigo && (
                      <span className="block truncate text-xs text-muted">{organization.codigo}</span>
                    )}

                    {organization.organizacion_id === lastId && <Badge tone="primary">Última usada</Badge>}
                  </span>
                </Link>

                <div className="flex shrink-0 items-center gap-2">
                  <Link
                    href={`/organizations/${organization.organizacion_id}`}
                    aria-label={`Abrir ${organization.nombre}`}
                    className={btnRowPrimary}
                  >
                    <ChevronRight className="h-4 w-4" aria-hidden="true" />
                  </Link>

                  <SuperAdminOnly>
                    <RowActionsMenu label={`Acciones de ${organization.nombre}`}>
                      <RowMenuLink href={`/organizations/${organization.organizacion_id}/edit`} icon={Pencil}>
                        Editar
                      </RowMenuLink>
                    </RowActionsMenu>
                  </SuperAdminOnly>
                </div>
              </li>
            ))}
          </ul>

          {/* Tablet y escritorio. */}
          <div className="hidden overflow-x-auto md:block">
            <table className={tableClass} aria-label="Organizaciones">
              <thead className={theadClass}>
                <tr>
                  <th scope="col" className={thClass}>Organización</th>
                  {showCode && <th scope="col" className={thClass}>Código</th>}
                  {showProject && <th scope="col" className={`${thClass} hidden lg:table-cell`}>Proyecto BigQuery</th>}
                  <th scope="col" className={`${thClass} text-right`}>Acciones</th>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {visible.map((organization) => (
                  <tr key={organization.organizacion_id} className={`${trClass} align-middle`}>
                    <td className={tdWrapClass}>
                      <Link
                        href={`/organizations/${organization.organizacion_id}`}
                        className="group flex items-center gap-3"
                      >
                        <OrgAvatar organization={organization} />

                        <span className="min-w-0 truncate font-medium text-ink group-hover:text-primary">
                          {organization.nombre}
                        </span>

                        {organization.organizacion_id === lastId && <Badge tone="primary">Última usada</Badge>}
                      </Link>
                    </td>

                    {showCode && (
                      <td className={tdMutedClass}>{organization.codigo ?? "—"}</td>
                    )}

                    {showProject && (
                      <td className={`${tdMutedClass} hidden lg:table-cell`}>
                        <span className="block max-w-[16rem] truncate" title={organization.proyecto_bigquery}>
                          {organization.proyecto_bigquery ?? "—"}
                        </span>
                      </td>
                    )}

                    <td className={tdWrapClass}>
                      <div className="flex items-center justify-end gap-2">
                        <Link
                          href={`/organizations/${organization.organizacion_id}`}
                          aria-label={`Abrir ${organization.nombre}`}
                          className={btnRowPrimary}
                        >
                          <span className="hidden lg:inline">Abrir</span>
                          <ChevronRight className="h-4 w-4" aria-hidden="true" />
                        </Link>

                        <SuperAdminOnly>
                          <RowActionsMenu label={`Acciones de ${organization.nombre}`}>
                            <RowMenuLink href={`/organizations/${organization.organizacion_id}/edit`} icon={Pencil}>
                              Editar
                            </RowMenuLink>
                          </RowActionsMenu>
                        </SuperAdminOnly>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}
