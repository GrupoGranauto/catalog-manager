import NewCatalogForm from "@/components/NewCatalogForm";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";

interface NewCatalogPageProps {
  params: Promise<{
    organizationId: string;
  }>;
}

export default async function NewCatalogPage({
  params,
}: NewCatalogPageProps) {
  const { organizationId } = await params;

  return (
    <PageContainer narrow>
      <PageHeader
        title="Nuevo catálogo"
        description="Define la metadata del catálogo. Los campos y la tabla física se configuran después."
      />

      <NewCatalogForm organizationId={organizationId} />
    </PageContainer>
  );
}
