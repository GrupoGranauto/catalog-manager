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

import QuickExportButton from "@/components/QuickExportButton";
import Can from "@/components/Can";
import DeactivateCatalogButton from "@/components/DeactivateCatalogButton";
import OrganizationLogo from "@/components/OrganizationLogo";
import { OrganizationTabList, OrganizationTabPanel, OrganizationTabsProvider } from "@/components/OrganizationTabs";
import FavoriteStar from "@/components/dashboard/FavoriteStar";
import ObjectivesView from "@/components/objectives/ObjectivesView";
import PlanList from "@/components/objectives/PlanList";
import { SidebarCatalogsSync } from "@/components/shell/ShellContext";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import OrgAvatar from "@/components/ui/OrgAvatar";
import { LogoSurface } from "@/components/ui/OrganizationLogoSurface";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import RowActionsMenu from "@/components/ui/RowActionsMenu";
import Toolbar from "@/components/ui/Toolbar";
import ThemedWordmark from "@/components/ui/ThemedWordmark";
import { btnPrimary, btnRowPrimary, btnSecondary } from "@/components/ui/buttons";
import {
  tableClass,
  tbodyClass,
  tdClass,
  tdMutedClass,
  tdWrapClass,
  theadClass,
  thClass,
  trClass,
} from "@/components/ui/table";
import { plansUiEnabled } from "@/lib/objectivePlans";
import { getCatalogs } from "@/services/catalogs";
import { getObjectivePlans } from "@/services/objectivePlans";
import { newRecordHref } from "@/lib/returnTo";
import { getFavorites } from "@/services/dashboard";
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
  const [catalogsResult, organizationsResult, favoritesResult, plans] = await Promise.all([
    getCatalogs(organizationId, true, true).then(
      (data) => ({ data, error: null as unknown }),
      (error: unknown) => ({ data: null as CatalogsResponse | null, error })
    ),
    getOrganizations().then(
      (data) => ({ data, error: null as unknown }),
      (error: unknown) => ({ data: null, error })
    ),
    // Favoritos propios (una lectura ligera). Un fallo solo oculta las estrellas: el listado sigue funcionando.
    getFavorites(organizationId).then(
      (data) => ({ data, error: null as unknown }),
      (error: unknown) => ({ data: null, error })
    ),
    // Planes de objetivos (función apagada por omisión). Un fallo solo oculta la pestaña.
    plansUiEnabled() ? getObjectivePlans(organizationId).catch(() => []) : [],
  ]);

  if (catalogsResult.error !== null) {
    if (isRedirectError(catalogsResult.error)) {
      throw catalogsResult.error;
    }
    // M9-N4: el 403 ya redirige en services/api; un fallo del servidor o de red no se presenta como falta de acceso.
    if (!(catalogsResult.error instanceof Error && catalogsResult.error.message.startsWith("Error API: 404"))) {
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

  if (favoritesResult.error !== null && isRedirectError(favoritesResult.error)) {
    throw favoritesResult.error;
  }

  const favoritesAvailable = favoritesResult.data?.disponible === true;
  const favoriteIds = new Set(favoritesResult.data?.favoritos ?? []);

  const newCatalogHref = `/organizations/${organizationId}/catalogs/new`;

  // La tabla física es infraestructura: solo la envía el backend a ADMIN y SUPER_ADMIN; la columna existe solo si llegó (sin columna vacía para VIEWER y EDITOR).
  const showTable = response.data.some((catalog) => catalog.tabla_bigquery !== undefined);

  const catalogsPanel = (
    <>
      <Card padded={false} className="overflow-hidden">
        <div className="border-b border-line p-4">
          <Toolbar
            ariaLabel="Acciones de los catálogos"
            start={
              <div className="min-w-0">
                <h2 className="text-base font-semibold text-ink">
                  Catálogos <span className="font-normal text-muted">({response.total})</span>
                </h2>

                <p className="mt-0.5 text-sm text-muted">
                  Administra los catálogos disponibles para esta organización.
                </p>
              </div>
            }
            end={
              <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                <Link
                  href={`/organizations/${organizationId}/catalogs/inactive`}
                  className={btnSecondary}
                >
                  <Archive className="h-4 w-4" aria-hidden="true" />
                  Catálogos inactivos
                </Link>
              </Can>
            }
          />
        </div>

      {response.total === 0 ? (
          <EmptyState
            icon={Library}
            title="Esta organización todavía no tiene catálogos"
            description="Crea el primero con «Nuevo catálogo» para empezar a administrar sus registros."
          />
      ) : (
        <>
          {/* Móvil (< 768 px): una tarjeta por catálogo, sin scroll horizontal. */}
          <ul className="divide-y divide-line md:hidden">
            {response.data.map((catalog: Catalog) => {
              const href = `/organizations/${organizationId}/catalogs/${catalog.catalogo_id}`;

              return (
                <li key={catalog.catalogo_id} className="flex items-center gap-3 p-4">
                  <Link href={href} className="group flex min-w-0 flex-1 items-center gap-3">
                    <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary-soft text-primary">
                      <Database className="h-[18px] w-[18px]" aria-hidden="true" />
                    </span>

                    <span className="min-w-0">
                      <span className="block truncate font-medium text-ink group-hover:text-primary">
                        {catalog.nombre}
                      </span>

                      <span className="mt-0.5 block truncate text-xs text-muted">
                        {catalog.descripcion || "Sin descripción"}
                      </span>

                      <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                        <span className="mt-1 block">
                          <Badge tone={catalog.permite_imagenes ? "primary" : "neutral"}>
                            {catalog.permite_imagenes ? "Permite imágenes" : "Sin imágenes"}
                          </Badge>
                        </span>
                      </Can>
                    </span>
                  </Link>

                  <div className="flex shrink-0 items-center gap-2">
                    {favoritesAvailable && (
                      <FavoriteStar organizationId={organizationId} catalogId={catalog.catalogo_id} catalogName={catalog.nombre} initial={favoriteIds.has(catalog.catalogo_id)} />
                    )}

                    <Link href={href} aria-label={`Abrir ${catalog.nombre}`} className={btnRowPrimary}>
                      <ChevronRight className="h-4 w-4" aria-hidden="true" />
                    </Link>

                    <Can organizationId={organizationId} capability="WRITE_RECORDS">
                      {catalog.puede_capturar === true && (
                        <Link href={newRecordHref(organizationId, catalog.catalogo_id, `/organizations/${organizationId}`)} aria-label={`Nuevo registro en ${catalog.nombre}`} data-tooltip="Nuevo registro" className={btnRowPrimary}>
                          <Plus className="h-4 w-4" aria-hidden="true" />
                        </Link>
                      )}
                    </Can>

                    <QuickExportButton catalogId={catalog.catalogo_id} catalogName={catalog.nombre} />

                    {/* Desactivar/eliminar un catálogo: solo ADMIN y SUPER_ADMIN (no se renderiza para VIEWER ni EDITOR). Va en el menú, al final. */}
                    <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                      <RowActionsMenu label={`Acciones de ${catalog.nombre}`}>
                        <DeactivateCatalogButton catalogId={catalog.catalogo_id} asMenuItem />
                      </RowActionsMenu>
                    </Can>
                  </div>
                </li>
              );
            })}
          </ul>

          <div className="hidden overflow-x-auto md:block">
            <table className={tableClass} aria-label="Catálogos">
              <thead className={theadClass}>
                <tr>
                  <th scope="col" className={thClass}>Catálogo</th>
                  {showTable && <th scope="col" className={thClass}>Tabla</th>}
                  {/* "Permite imágenes" describe la configuración del catálogo: solo ADMIN y SUPER_ADMIN. (La foto de un registro sí la ve quien puede ver el registro.) */}
                  <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                    <th scope="col" className={thClass}>Imágenes</th>
                  </Can>
                  <th scope="col" className={`${thClass} text-right`}>Acciones</th>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {response.data.map((catalog: Catalog) => {
                  const href = `/organizations/${organizationId}/catalogs/${catalog.catalogo_id}`;

                  return (
                    <tr key={catalog.catalogo_id} className={`${trClass} align-middle`}>
                      <td className={tdWrapClass}>
                        <Link href={href} className="group flex items-center gap-3">
                          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary-soft text-primary">
                            <Database className="h-[18px] w-[18px]" aria-hidden="true" />
                          </span>

                          <span className="min-w-0">
                            <span className="block font-medium text-ink group-hover:text-primary">
                              {catalog.nombre}
                            </span>

                            <span className="mt-0.5 block max-w-md truncate text-xs text-muted">
                              {catalog.descripcion || "Sin descripción"}
                            </span>
                          </span>
                        </Link>
                      </td>

                      {showTable && (
                        <td className={tdMutedClass}>
                          <span className="block max-w-[14rem] truncate" data-tooltip={catalog.tabla_bigquery}>
                            {catalog.tabla_bigquery ?? "—"}
                          </span>
                        </td>
                      )}

                      <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                        <td className={tdClass}>
                          <Badge tone={catalog.permite_imagenes ? "primary" : "neutral"}>
                            {catalog.permite_imagenes ? "Permite imágenes" : "Sin imágenes"}
                          </Badge>
                        </td>
                      </Can>

                      <td className={tdWrapClass}>
                        <div className="flex items-center justify-end gap-2">
                          {favoritesAvailable && (
                            <FavoriteStar organizationId={organizationId} catalogId={catalog.catalogo_id} catalogName={catalog.nombre} initial={favoriteIds.has(catalog.catalogo_id)} />
                          )}

                          <Link
                            href={href}
                            aria-label={`Abrir ${catalog.nombre}`}
                            className={btnRowPrimary}
                          >
                            <span className="hidden lg:inline">Abrir</span>
                            <ChevronRight className="h-4 w-4" aria-hidden="true" />
                          </Link>

                          <Can organizationId={organizationId} capability="WRITE_RECORDS">
                            {catalog.puede_capturar === true && (
                              <Link href={newRecordHref(organizationId, catalog.catalogo_id, `/organizations/${organizationId}`)} aria-label={`Nuevo registro en ${catalog.nombre}`} data-tooltip="Nuevo registro" className={btnRowPrimary}>
                                <Plus className="h-4 w-4" aria-hidden="true" />
                              </Link>
                            )}
                          </Can>

                          <QuickExportButton catalogId={catalog.catalogo_id} catalogName={catalog.nombre} />

                          {/* Desactivar/eliminar un catálogo: solo ADMIN y SUPER_ADMIN (no se renderiza para VIEWER ni EDITOR). Va en el menú ⋮, al final. */}
                          <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                            <RowActionsMenu label={`Acciones de ${catalog.nombre}`}>
                              <DeactivateCatalogButton catalogId={catalog.catalogo_id} asMenuItem />
                            </RowActionsMenu>
                          </Can>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
      </Card>
    </>
  );

  // Datos generales: solo lectura. Reordena lo que la página ya recibía (nada nuevo): la metadata administrativa conserva exactamente sus reglas de visibilidad.
  const generalPanel = organization ? (
    <>
      <div className="grid gap-6 md:grid-cols-[minmax(0,1fr)_16rem] lg:grid-cols-[minmax(0,1fr)_20rem]">
        <section>
          <h2 className="text-base font-semibold text-ink">Información general</h2>

          <dl className="mt-3 divide-y divide-line border-y border-line">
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

        <section>
          <h2 className="text-base font-semibold text-ink">Identidad</h2>

          <p className="mt-0.5 text-sm text-muted">
            Logotipo y elementos visuales de la organización.
          </p>

          <div className="mt-3">
            <OrganizationLogo
              organizationId={organizationId}
              organizationName={organization.nombre}
              variant="identity"
              hasLogo={organization.tiene_logo}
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
        <section>
          <h2 className="text-base font-semibold text-ink">Información administrativa</h2>

          <dl className="mt-3 divide-y divide-line border-y border-line">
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

      <OrganizationTabsProvider plans={plans.length > 0}>
        <PageHeader
          title={organizationName}
          description="Administración de la organización y sus catálogos."
          leading={
            <OrganizationLogo
              organizationId={organizationId}
              organizationName={organizationName}
              hasLogo={organization?.tiene_logo}
              variant="header"
              fallback={<OrgAvatar organization={organization ?? { nombre: organizationName }} size="lg" />}
            />
          }
          status={
            organization ? (
              <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                <Badge tone={organization.activo ? "success" : "neutral"}>
                  {organization.activo ? "Activa" : "Inactiva"}
                </Badge>
              </Can>
            ) : undefined
          }
          actions={
            <>
              {organization && (
                <Can organizationId={organizationId} capability="VIEW_ADMIN_METADATA">
                  <Link href={`/organizations/${organizationId}/edit`} className={btnSecondary}>
                    <Settings className="h-4 w-4" aria-hidden="true" />
                    Configurar organización
                  </Link>
                </Can>
              )}

              {/* Acción principal de la organización: visible en las dos pestañas (misma capacidad que antes). */}
              <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                <Link href={newCatalogHref} className={btnPrimary}>
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Nuevo catálogo
                </Link>
              </Can>
            </>
          }
          nav={<OrganizationTabList />}
        />

        {/* Dominios de correo y logo se administran en «Configurar organización», no aquí. */}

        <OrganizationTabPanel id="catalogs">{catalogsPanel}</OrganizationTabPanel>

        <OrganizationTabPanel id="general">{generalPanel}</OrganizationTabPanel>

        {plans.length > 0 && (
          <OrganizationTabPanel id="plans">
            <PlanList organizationId={organizationId} plans={plans} />
          </OrganizationTabPanel>
        )}

        {plans.length > 0 && (
          <OrganizationTabPanel id="objectives" lazy>
            <ObjectivesView organizationId={organizationId} organizationName={organizationName} plans={plans} />
          </OrganizationTabPanel>
        )}
      </OrganizationTabsProvider>
    </PageContainer>
  );
}
