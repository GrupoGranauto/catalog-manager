import DynamicRecordForm from "@/components/DynamicRecordForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { isHistoricCatalog } from "@/lib/catalogVigencia";
import { getCatalogSchema } from "@/services/catalogSchema";

interface NewRecordPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
  }>;
}

export default async function NewRecordPage({
  params,
}: NewRecordPageProps) {
  const { organizationId, catalogId } =
    await params;

  const schema =
    await getCatalogSchema(catalogId);

  return (
    <PageContainer medium>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title="Nuevo registro"
        description={schema.catalog.nombre}
      />

      <DynamicRecordForm
        organizationId={organizationId}
        catalogId={catalogId}
        fields={schema.fields}
        historic={isHistoricCatalog(schema.catalog)}
      />
    </PageContainer>
  );
}
