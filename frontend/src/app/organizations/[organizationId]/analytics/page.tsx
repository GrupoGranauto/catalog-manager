import AnalyticsView from "@/components/analytics/AnalyticsView";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { periodFromQuery } from "@/lib/dashboard";

interface AnalyticsPageProps {
  params: Promise<{ organizationId: string }>;
  searchParams: Promise<{ period?: string | string[] }>;
}

// Seccion independiente, disponible para todos los roles. La pagina solo la monta: los datos los pide la vista al entrar (no se ejecutan consultas analiticas en Inicio) y el backend decide su alcance.
export default async function AnalyticsPage({ params, searchParams }: AnalyticsPageProps) {
  const { organizationId } = await params;
  const { period } = await searchParams;

  return (
    <PageContainer>
      <PageHeader title="Análisis y estadísticas" description="Distribución y actividad de tu organización." />

      <AnalyticsView organizationId={organizationId} initialPeriod={periodFromQuery(period)} />
    </PageContainer>
  );
}
