"use client";

import { ChevronRight, Pencil, SearchX } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import SuperAdminOnly from "@/components/SuperAdminOnly";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import OrgAvatar from "@/components/ui/OrgAvatar";
import SearchInput from "@/components/ui/SearchInput";
import Toolbar from "@/components/ui/Toolbar";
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
import type { Organization } from "@/types/organization";

// Listado de organizaciones (tabla compacta, no tarjetas): una fila por organización con su identidad, código y proyecto, y la acción de abrir como acción principal.
export default function OrganizationsGrid({
  organizations,
}: {
  organizations: Organization[];
}) {
  const [search, setSearch] = useState("");

  const term = search.trim().toLowerCase();

  const visible = term
    ? organizations.filter((org) =>
        [org.nombre, org.codigo].some((value) =>
          (value ?? "").toLowerCase().includes(term)
        )
      )
    : organizations;

  // El código y el proyecto son metadata administrativa: las columnas solo existen si el backend los envió (SUPER_ADMIN / ADMIN de esa organización).
  const showCode = organizations.some((organization) => organization.codigo !== undefined);
  const showProject = organizations.some((organization) => organization.proyecto_bigquery !== undefined);

  return (
    <div className="space-y-4">
      <Toolbar
        ariaLabel="Buscar organizaciones"
        start={
          <SearchInput
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Buscar organización..."
            aria-label="Buscar organización"
            className="max-w-md flex-1"
          />
        }
        end={
          <p className="text-sm text-muted" aria-live="polite">
            {visible.length === organizations.length
              ? `${organizations.length} ${organizations.length === 1 ? "organización" : "organizaciones"}`
              : `${visible.length} de ${organizations.length} organizaciones`}
          </p>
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
          />
        </Card>
      ) : (
        <Card padded={false} className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead className={theadClass}>
                <tr>
                  <th className={thClass}>Organización</th>
                  {showCode && <th className={thClass}>Código</th>}
                  {showProject && <th className={`${thClass} hidden md:table-cell`}>Proyecto BigQuery</th>}
                  <th className={`${thClass} text-right`}>Acciones</th>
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
                      </Link>
                    </td>

                    {showCode && (
                      <td className={tdMutedClass}>{organization.codigo ?? "—"}</td>
                    )}

                    {showProject && (
                      <td className={`${tdMutedClass} hidden md:table-cell`}>
                        <span className="block max-w-[16rem] truncate" title={organization.proyecto_bigquery}>
                          {organization.proyecto_bigquery ?? "—"}
                        </span>
                      </td>
                    )}

                    <td className={tdWrapClass}>
                      <div className="flex items-center justify-end gap-2">
                        <SuperAdminOnly>
                          <Link
                            href={`/organizations/${organization.organizacion_id}/edit`}
                            aria-label={`Editar ${organization.nombre}`}
                            className={btnRowPrimary}
                          >
                            <Pencil className="h-4 w-4" aria-hidden="true" />
                            <span className="hidden lg:inline">Editar</span>
                          </Link>
                        </SuperAdminOnly>

                        <Link
                          href={`/organizations/${organization.organizacion_id}`}
                          aria-label={`Abrir ${organization.nombre}`}
                          className={btnRowPrimary}
                        >
                          <span className="hidden lg:inline">Abrir</span>
                          <ChevronRight className="h-4 w-4" aria-hidden="true" />
                        </Link>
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
