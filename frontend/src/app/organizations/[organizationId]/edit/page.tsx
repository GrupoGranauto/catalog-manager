import { notFound } from "next/navigation";

import OrganizationSettings from "@/components/OrganizationSettings";
import OrgAvatar from "@/components/ui/OrgAvatar";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { getOrganizations } from "@/services/organizations";

interface EditOrganizationPageProps {
  params: Promise<{
    organizationId: string;
  }>;
}

export default async function EditOrganizationPage({
  params,
}: EditOrganizationPageProps) {
  const { organizationId } = await params;

  const response = await getOrganizations();
  const organization = response.data.find(
    (org) => org.organizacion_id === organizationId
  );

  if (!organization) {
    notFound();
  }

  return (
    <PageContainer medium>
      <PageHeader
        leading={<OrgAvatar organization={organization} />}
        title="Configuración de la organización"
        description="Administra la configuración disponible para esta organización."
      />

      <OrganizationSettings organization={organization} />
    </PageContainer>
  );
}
