import AuditLog from "@/components/AuditLog";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { getOrganizationAudit } from "@/services/audit";

interface AuditPageProps {
  params: Promise<{
    organizationId: string;
  }>;
}

export default async function AuditPage({
  params,
}: AuditPageProps) {
  const { organizationId } = await params;

  const response = await getOrganizationAudit(organizationId);

  return (
    <PageContainer>
      <PageHeader
        title="Auditoría"
        description={`Últimas ${response.total} acciones registradas en esta organización.`}
      />

      <AuditLog events={response.data} />
    </PageContainer>
  );
}
