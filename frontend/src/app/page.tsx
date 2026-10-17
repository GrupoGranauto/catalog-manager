import { Plus } from "lucide-react";
import Link from "next/link";

import OrganizationsGrid from "@/components/OrganizationsGrid";
import SuperAdminOnly from "@/components/SuperAdminOnly";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { btnPrimary } from "@/components/ui/buttons";
import { getOrganizations } from "@/services/organizations";

export default async function Home() {
  const response = await getOrganizations();

  return (
    <PageContainer>
      <PageHeader
        title="Organizaciones"
        description="Selecciona una organización para administrar sus catálogos."
        actions={
          <SuperAdminOnly>
            <Link href="/organizations/new" className={btnPrimary}>
              <Plus className="h-4 w-4" aria-hidden="true" />
              Nueva organización
            </Link>
          </SuperAdminOnly>
        }
      />

      <OrganizationsGrid organizations={response.data} />
    </PageContainer>
  );
}
