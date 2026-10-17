import NewCatalogFieldForm from "@/components/NewCatalogFieldForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { getCatalogSchema } from "@/services/catalogSchema";

interface NewCatalogFieldPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
  }>;
}

export default async function NewCatalogFieldPage({
  params,
}: NewCatalogFieldPageProps) {
  const { organizationId, catalogId } = await params;

  const schema = await getCatalogSchema(catalogId);

  const nextOrden = schema.fields.length + 1;

  return (
    <PageContainer>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title="Nuevo campo"
        description={schema.catalog.nombre}
      />

      <NewCatalogFieldForm
        organizationId={organizationId}
        catalogId={catalogId}
        nextOrden={nextOrden}
      />
    </PageContainer>
  );
}
