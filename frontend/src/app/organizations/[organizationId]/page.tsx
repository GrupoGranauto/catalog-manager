import {
  Archive,
  ChevronRight,
  Database,
  Library,
  Plus,
  Settings,
  ShieldAlert,
} from "lucide-react";
import type { ReactNode } from "react";
import Link from "next/link";

import Can from "@/components/Can";
import DeactivateCatalogButton from "@/components/DeactivateCatalogButton";
import OrganizationLogo from "@/components/OrganizationLogo";
import OrganizationTabs from "@/components/OrganizationTabs";
import { SidebarCatalogsSync } from "@/components/shell/ShellContext";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import OrgAvatar from "@/components/ui/OrgAvatar";
import { LogoSurface } from "@/components/ui/OrganizationLogoSurface";
import PageContainer from "@/components/ui/PageContainer";
import ThemedWordmark from "@/components/ui/ThemedWordmark";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { getCatalogs } from "@/services/catalogs";
import { getOrganizations } from "@/services/organizations";
import { isRedirectError } from "@/services/api";
import type { Catalog, CatalogsResponse } from "@/types/catalog";
import type { Organization } from "@/types/organization";

interface OrganizationPageProps {
  params: Promise<{
    organizationId: string;
  }>;
}

// Fila de datos de solo lectura: etiqueta secundaria a la izquierda, valor a la derecha (se apila en móvil).
function InfoRow({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="grid gap-1 py-3.5 sm:grid-cols-[11rem_minmax(0,1fr)] sm:items-center sm:gap-4">
      <dt className="text-sm text-muted">{label}</dt>

      <dd className="min-w-0 break-words text-[15px] text-ink">
        {value || "—"}
      </dd>
    </div>
  );
}

export default async function OrganizationPage({
  params,
}: OrganizationPageProps) {
  const { organizationId } = await params;

  let response: CatalogsResponse | null = null;
  let forbidden = false;

  // Catálogos y datos de la organización (endpoint existente, solo para la
  // cabecera) se piden a la vez; cada resultado se evalúa por separado.
  const [catalogsResult, organizationsResult] = await Promise.all([
    getCatalogs(organizationId).then(
      (data) => ({ data, error: null as unknown }),
      (error: unknown) => ({ data: null as CatalogsResponse | null, error })
    ),
    getOrganizations().then(
      (data) => ({ data, error: null as unknown }),
      (error: unknown) => ({ data: null, error })
    ),
  ]);

  if (catalogsResult.error !== null) {
    if (isRedirectError(catalogsResult.error)) {
      throw catalogsResult.error;
    }
    forbidden = true;
  } else {
    response = catalogsResult.data;
  }

  if (forbidden || !response) {
    return (
      <PageContainer narrow>
        <Card padded={false}>
          <EmptyState
            icon={ShieldAlert}
            title="No tienes acceso a esta organización."
            description="Pide a un administrador que te asigne un rol en ella."
            action={
              <Link href="/" className={btnSecondary}>
                Volver a organizaciones
              </Link>
            }
          />
        </Card>
      </PageContainer>
    );
  }

  // Si los datos de la organización no se pudieron leer, la página sigue
  // funcionando con los catálogos.
  let organization: Organization | null = null;

  if (organizationsResult.error !== null) {
    if (isRedirectError(organizationsResult.error)) {
      throw organizationsResult.error;
    }
  } else {
    organization =
      organizationsResult.data?.data.find(
        (org) => org.organizacion_id === organizationId
      ) || null;
  }

  const organizationName = organization?.nombre || "Organización";

  const catalogsPanel = (
    <>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold text-ink">
            {`Catálogos (${response.total})`}
          </h2>

          <p className="mt-0.5 text-sm text-muted">
            Administra los catálogos disponibles para esta organización.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Can organizationId={organizationId} capability="MANAGE_CATALOG">
            <Link
              href={`/organizations/${organizationId}/catalogs/inactive`}
              className={btnSecondary}
            >
              <Archive className="h-4 w-4" aria-hidden="true" />
              Catálogos inactivos
            </Link>
          </Can>

          <Can organizationId={organizationId} capability="MANAGE_CATALOG">
            <Link
              href={`/organizations/${organizationId}/catalogs/new`}
              className={btnPrimary}
            >
              <Plus className="h-4 w-4" aria-hidden="true" />
              Nuevo catálogo
            </Link>
          </Can>
        </div>
      </div>

      {response.total === 0 ? (
        <Card padded={false}>
          <EmptyState
            icon={Library}
            title="Esta organización todavía no tiene catálogos"
            description="Crea el primero para empezar a administrar sus registros."
            action={
              <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                <Link
                  href={`/organizations/${organizationId}/catalogs/new`}
                  className={btnPrimary}
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Nuevo catálogo
                </Link>
              </Can>
            }
          />
        </Card>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {response.data.map((catalog: Catalog) => (
            <div
              key={catalog.catalogo_id}
              className="flex flex-col rounded-lg border border-line bg-surface transition hover:border-primary-soft-border hover:shadow-ai-1"
            >
              <Link
                href={`/organizations/${organizationId}/catalogs/${catalog.catalogo_id}`}
                className="group flex flex-1 gap-4 p-5"
              >
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-primary-soft text-primary">
                  <Database className="h-5 w-5" aria-hidden="true" />
                </span>

                <div className="min-w-0 flex-1">
                  <h3 className="truncate text-base font-semibold text-ink">
                    {catalog.nombre}
                  </h3>

                  <p className="mt-1 line-clamp-2 text-sm text-muted">
                    {catalog.descripcion || "Sin descripción"}
                  </p>

                  {catalog.tabla_bigquery !== undefined && (
                    <p
                      className="mt-3 truncate text-xs text-muted/80"
                      title={catalog.tabla_bigquery}
                    >
                      Tabla: {catalog.tabla_bigquery}
                    </p>
                  )}

                  {/* "Permite imágenes" describe la configuración del catálogo: solo ADMIN y SUPER_ADMIN. (La foto de un registro sí la ve quien puede ver el registro.) */}
                  <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                    <div className="mt-3">
                      <Badge tone={catalog.permite_imagenes ? "primary" : "neutral"}>
                        {catalog.permite_imagenes
                          ? "Permite imágenes"
                          : "Sin imágenes"}
                      </Badge>
                    </div>
                  </Can>
                </div>

                <ChevronRight
                  className="h-4 w-4 shrink-0 text-muted/60 transition group-hover:translate-x-0.5 group-hover:text-primary"
                  aria-hidden="true"
                />
              </Link>

              {/* Desactivar/eliminar un catálogo: solo ADMIN y SUPER_ADMIN (no se renderiza para VIEWER ni EDITOR). */}
              <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                <div className="border-t border-line px-5 py-3">
                  <DeactivateCatalogButton catalogId={catalog.catalogo_id} />
                </div>
              </Can>
            </div>
          ))}
        </div>
      )}
    </>
  );

  // Datos generales: solo lectura. Reordena lo que la página ya recibía (nada nuevo): la metadata administrativa conserva exactamente sus reglas de visibilidad.
  const generalPanel = organization ? (
    <>
      <div className="grid gap-6 md:grid-cols-[minmax(0,1fr)_16rem] lg:grid-cols-[minmax(0,1fr)_20rem]">
        <section className="rounded-lg border border-line bg-surface">
          <div className="border-b border-line px-5 py-4">
            <h2 className="text-lg font-semibold text-ink">Información general</h2>
          </div>

          <dl className="divide-y divide-line px-5">
            <InfoRow label="Nombre" value={organization.nombre} />

            {/* Código y estado: metadata administrativa, solo ADMIN y SUPER_ADMIN (VIEWER y EDITOR no los reciben; no queda fila vacía). */}
            <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
              <InfoRow label="Código" value={organization.codigo ?? null} />
            </Can>

            <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
              <InfoRow
                label="Estado"
                value={
                  <Badge tone={organization.activo ? "success" : "neutral"}>
                    {organization.activo ? "Activa" : "Inactiva"}
                  </Badge>
                }
              />
            </Can>
          </dl>
        </section>

        <section className="rounded-lg border border-line bg-surface">
          <div className="border-b border-line px-5 py-4">
            <h2 className="text-lg font-semibold text-ink">Identidad</h2>

            <p className="mt-0.5 text-sm text-muted">
              Logotipo y elementos visuales de la organización.
            </p>
          </div>

          <div className="p-5">
            <OrganizationLogo
              organizationId={organizationId}
              organizationName={organization.nombre}
              variant="identity"
              fallback={
                <LogoSurface variant="identity">
                  <ThemedWordmark className="w-40" />
                </LogoSurface>
              }
            />
          </div>
        </section>
      </div>

      {/* Información administrativa: solo ADMIN y SUPER_ADMIN, y solo lo que el backend envió (presencia del campo). */}
      <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
        <section className="rounded-lg border border-line bg-table-head">
          <div className="border-b border-line px-5 py-4">
            <h2 className="text-lg font-semibold text-ink">Información administrativa</h2>
          </div>

          <dl className="divide-y divide-line px-5">
            {organization.proyecto_bigquery !== undefined && (
              <InfoRow
                label="Proyecto BigQuery"
                value={organization.proyecto_bigquery}
              />
            )}
            {organization.dataset_catalogos !== undefined && (
              <InfoRow
                label="Dataset"
                value={organization.dataset_catalogos}
              />
            )}
            {organization.ruta_ftp_base !== undefined && (
              <InfoRow label="Ruta FTP" value={organization.ruta_ftp_base} />
            )}
          </dl>
        </section>
      </Can>
    </>
  ) : (
    <p className="text-sm text-muted">
      No se pudieron cargar los datos de la organización.
    </p>
  );

  return (
    <PageContainer>
      {/* Publica para el submenú del menú lateral los mismos catálogos activos que se muestran abajo (id y nombre, mismo orden). */}
      <SidebarCatalogsSync
        organizationId={organizationId}
        catalogs={response.data.map(({ catalogo_id, nombre }) => ({ catalogo_id, nombre }))}
      />

      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex min-w-0 items-center gap-4">
          <OrganizationLogo
            organizationId={organizationId}
            organizationName={organizationName}
            variant="header"
            fallback={<OrgAvatar organization={organization ?? { nombre: organizationName }} size="lg" />}
          />

          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <h1 className="truncate text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
                {organizationName}
              </h1>

              {/* Estado (Activa/Inactiva): metadata administrativa, solo ADMIN y SUPER_ADMIN; sin badge no queda hueco en el encabezado. */}
              {organization && (
                <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                  <Badge tone={organization.activo ? "success" : "neutral"}>
                    {organization.activo ? "Activa" : "Inactiva"}
                  </Badge>
                </Can>
              )}
            </div>

            <p className="mt-1 text-sm text-muted sm:text-[15px]">
              Administración de la organización y sus catálogos.
            </p>
          </div>
        </div>

        {organization && (
          <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
            <Link
              href={`/organizations/${organizationId}/edit`}
              className="inline-flex shrink-0 items-center justify-center gap-2 self-start whitespace-nowrap min-h-10 rounded-md border border-primary-soft-border bg-surface px-4 text-sm font-medium text-primary transition-colors duration-100 hover:bg-primary-soft"
            >
              <Settings className="h-4 w-4" aria-hidden="true" />
              Configurar organización
            </Link>
          </Can>
        )}
      </div>

      {/* Dominios de correo y logo se administran en «Configurar organización», no aquí. */}

      <OrganizationTabs catalogs={catalogsPanel} general={generalPanel} />
    </PageContainer>
  );
}
