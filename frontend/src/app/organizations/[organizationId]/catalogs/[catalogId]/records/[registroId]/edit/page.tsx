import DynamicRecordForm from "@/components/DynamicRecordForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { isHistoricCatalog } from "@/lib/catalogVigencia";
import { getCatalogSchema } from "@/services/catalogSchema";
import { getRecord } from "@/services/records";

interface EditRecordPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
    registroId: string;
  }>;
}

export default async function EditRecordPage({
  params,
}: EditRecordPageProps) {
  const {
    organizationId,
    catalogId,
    registroId,
  } = await params;

  const [schema, record] =
    await Promise.all([
      getCatalogSchema(catalogId),
      getRecord(
        catalogId,
        registroId
      ),
    ]);

  return (
    <PageContainer medium>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title={isHistoricCatalog(schema.catalog) ? "Corregir versión" : "Editar registro"}
        description={schema.catalog.nombre}
      />

      <DynamicRecordForm
        organizationId={
          organizationId
        }
        catalogId={catalogId}
        fields={schema.fields}
        mode="edit"
        registroId={registroId}
        initialData={record}
        historic={isHistoricCatalog(schema.catalog)}
      />
    </PageContainer>
  );
}
