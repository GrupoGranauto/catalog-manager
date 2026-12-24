import { notFound } from "next/navigation";

import { NewPlan } from "@/components/objectives/PlanPages";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { plansUiEnabled } from "@/lib/objectivePlans";

export default async function NewObjectivePlanPage({ params }: { params: Promise<{ organizationId: string }> }) {
  if (!plansUiEnabled()) notFound();

  const { organizationId } = await params;

  return (
    <PageContainer medium>
      <PageHeader title="Nuevo plan de objetivos" description="Configura dimensiones, indicadores, bloques, calendario y reglas." />
      <NewPlan organizationId={organizationId} />
    </PageContainer>
  );
}
