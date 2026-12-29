import { Plus } from "lucide-react";
import Link from "next/link";

import GeneralSummary from "@/components/dashboard/GeneralSummary";
import RefreshControl from "@/components/dashboard/RefreshControl";
import OrganizationsGrid from "@/components/OrganizationsGrid";
import SuperAdminOnly from "@/components/SuperAdminOnly";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { btnPrimary } from "@/components/ui/buttons";
import { isRedirectError } from "@/services/api";
import { getGeneralOverview } from "@/services/dashboard";
import { getOrganizations } from "@/services/organizations";
import type { GeneralOverview } from "@/types/dashboard";

// Inicio con varias organizaciones: indicadores consolidados de todas las autorizadas y una tarjeta por organización. Si el resumen no se pudo calcular, el selector sigue funcionando.
export default async function Home() {
  const response = await getOrganizations();
  let overview: GeneralOverview | null = null;

  try {
    overview = await getGeneralOverview();
  } catch (error) {
    if (isRedirectError(error)) {
      throw error;
    }
  }

  const stats = overview ? Object.fromEntries(overview.organizaciones.map((item) => [item.organizacion_id, { catalogos: item.catalogos, registros: item.registros }])) : undefined;

  const newOrganization = (
    <SuperAdminOnly>
      <Link href="/organizations/new" className={btnPrimary}>
        <Plus className="h-4 w-4" aria-hidden="true" />
        Nueva organización
      </Link>
    </SuperAdminOnly>
  );

  return (
    <PageContainer>
      <PageHeader
        title="Resumen general"
        description="Indicadores de todas tus organizaciones. Selecciona una para administrar sus catálogos."
        actions={
          <div className="flex w-full justify-end">
            {overview ? (
              <RefreshControl path="/dashboard/overview" updatedAt={overview.actualizado}>
                {newOrganization}
              </RefreshControl>
            ) : (
              newOrganization
            )}
          </div>
        }
      />

      {overview ? <GeneralSummary overview={overview} /> : <p className="text-sm text-muted">El resumen general no está disponible en este momento. Puedes abrir cualquier organización.</p>}

      <OrganizationsGrid organizations={response.data} stats={stats} />
    </PageContainer>
  );
}
