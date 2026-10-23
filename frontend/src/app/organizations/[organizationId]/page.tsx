import {
  Archive,
  ChevronRight,
  Database,
  Library,
  Pencil,
  Plus,
  ShieldAlert,
} from "lucide-react";
import Link from "next/link";

import Can from "@/components/Can";
import DeactivateCatalogButton from "@/components/DeactivateCatalogButton";
import SuperAdminOnly from "@/components/SuperAdminOnly";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import OrgAvatar from "@/components/ui/OrgAvatar";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import OrganizationDomains from "@/components/OrganizationDomains";
import OrganizationLogoManager from "@/components/OrganizationLogoManager";
import { hasTechnicalMetadata } from "@/lib/infrastructureVisibility";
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

function MetaItem({ label, value }: { label: string; value: string | null }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-medium uppercase tracking-wide text-muted">
        {label}
      </dt>

      <dd
        className="mt-0.5 truncate text-sm text-ink"
        title={value || undefined}
      >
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

  return (
    <PageContainer>
      <Card>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex min-w-0 items-center gap-4">
            <OrgAvatar name={organization?.nombre || "Organización"} size="lg" />

            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-3">
                <h1 className="truncate text-2xl font-bold tracking-tight text-ink">
                  {organization?.nombre || "Organización"}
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

              <p className="mt-1 text-sm text-muted">
                Catálogos y configuración de esta organización.
              </p>
            </div>
          </div>

          {organization && (
            <SuperAdminOnly>
              <Link
                href={`/organizations/${organizationId}/edit`}
                className={btnSecondary}
              >
                <Pencil className="h-4 w-4" aria-hidden="true" />
                Editar organización
              </Link>
            </SuperAdminOnly>
          )}
        </div>

        {/* Código y datos administrativos: solo ADMIN y SUPER_ADMIN (VIEWER y EDITOR reciben una vista funcional; el bloque completo, con su borde, no se dibuja). */}
        {organization && (
          <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
            <dl className="mt-6 grid gap-x-6 gap-y-4 border-t border-line pt-5 sm:grid-cols-2 lg:grid-cols-4">
              <MetaItem label="Código" value={organization.codigo ?? null} />

              {/* Metadata de infraestructura: solo se dibuja lo que el backend envió (SUPER_ADMIN / ADMIN de la organización). */}
              {organization.proyecto_bigquery !== undefined && (
                <MetaItem
                  label="Proyecto BigQuery"
                  value={organization.proyecto_bigquery}
                />
              )}
              {organization.dataset_catalogos !== undefined && (
                <MetaItem
                  label="Dataset"
                  value={organization.dataset_catalogos}
                />
              )}
              {organization.ruta_ftp_base !== undefined && (
                <MetaItem label="Ruta FTP" value={organization.ruta_ftp_base} />
              )}
            </dl>
          </Can>
        )}
      </Card>

      {/* Dominio de correo: solo para quien recibe la metadata administrativa de la organización (la decide el backend; presencia del dato). */}
      {organization && hasTechnicalMetadata(organization) && (
        <OrganizationDomains organizationId={organizationId} />
      )}

      {/* Logo de la organización: mismo criterio (presencia de la metadata administrativa). VIEWER y EDITOR no ven controles; el backend vuelve a autorizar. */}
      {organization && hasTechnicalMetadata(organization) && (
        <OrganizationLogoManager organizationId={organizationId} organizationName={organization.nombre} />
      )}

      <PageHeader
        title={`Catálogos (${response.total})`}
        description="Selecciona un catálogo para administrar sus registros."
        actions={
          <>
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
          </>
        }
      />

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
            <Card
              key={catalog.catalogo_id}
              padded={false}
              className="flex flex-col transition hover:-translate-y-0.5 hover:border-primary/30 hover:shadow-md"
            >
              <Link
                href={`/organizations/${organizationId}/catalogs/${catalog.catalogo_id}`}
                className="group flex flex-1 gap-4 p-5"
              >
                <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-primary-soft text-primary">
                  <Database className="h-5 w-5" aria-hidden="true" />
                </span>

                <div className="min-w-0 flex-1">
                  <h2 className="truncate text-base font-semibold text-ink">
                    {catalog.nombre}
                  </h2>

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
            </Card>
          ))}
        </div>
      )}
    </PageContainer>
  );
}
