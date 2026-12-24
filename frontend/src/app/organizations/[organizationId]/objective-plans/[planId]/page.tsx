import { notFound } from "next/navigation";

import { Plan } from "@/components/objectives/PlanPages";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { plansUiEnabled } from "@/lib/objectivePlans";

export default async function ObjectivePlanPage({ params }: { params: Promise<{ organizationId: string; planId: string }> }) {
  if (!plansUiEnabled()) notFound();

  const { organizationId, planId } = await params;

  return (
    <PageContainer medium>
      <PageHeader title="Plan de objetivos" description="Captura, aprobación y publicación por bloque y periodo." />
      <Plan organizationId={organizationId} planId={planId} />
    </PageContainer>
  );
}
