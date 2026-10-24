"use client";

import { ChevronRight, Pencil, SearchX } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import SuperAdminOnly from "@/components/SuperAdminOnly";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import OrgAvatar from "@/components/ui/OrgAvatar";
import SearchInput from "@/components/ui/SearchInput";
import { btnSecondary, btnSmall } from "@/components/ui/buttons";
import type { Organization } from "@/types/organization";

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

  return (
    <div className="space-y-5">
      <SearchInput
        value={search}
        onChange={(event) => setSearch(event.target.value)}
        placeholder="Buscar organización..."
        aria-label="Buscar organización"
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
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {visible.map((organization) => (
            <Card
              key={organization.organizacion_id}
              padded={false}
              className="flex flex-col transition hover:-translate-y-0.5 hover:border-primary/30 hover:shadow-md"
            >
              <Link
                href={`/organizations/${organization.organizacion_id}`}
                className="group flex flex-1 items-center gap-4 p-5"
              >
                <OrgAvatar organization={organization} />

                <div className="min-w-0 flex-1">
                  <h3 className="truncate text-base font-semibold text-ink">
                    {organization.nombre}
                  </h3>

                  {/* El codigo es metadata administrativa: solo se dibuja si el backend lo envio (SUPER_ADMIN / ADMIN de esa organizacion). */}
                  {organization.codigo !== undefined && (
                    <p className="mt-0.5 text-sm font-medium text-muted">
                      {organization.codigo}
                    </p>
                  )}

                  {/* Solo se dibuja si el backend lo envió (SUPER_ADMIN / ADMIN de la organización). */}
                  {organization.proyecto_bigquery !== undefined && (
                    <p
                      className="mt-1 truncate text-xs text-muted/80"
                      title={organization.proyecto_bigquery}
                    >
                      {organization.proyecto_bigquery}
                    </p>
                  )}
                </div>

                <ChevronRight
                  className="h-4 w-4 shrink-0 text-muted/60 transition group-hover:translate-x-0.5 group-hover:text-primary"
                  aria-hidden="true"
                />
              </Link>

              <SuperAdminOnly>
                <div className="border-t border-line px-5 py-3">
                  <Link
                    href={`/organizations/${organization.organizacion_id}/edit`}
                    className={`${btnSecondary} ${btnSmall}`}
                  >
                    <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                    Editar
                  </Link>
                </div>
              </SuperAdminOnly>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
