import CatalogUnavailable from "@/components/CatalogUnavailable";
import RecordCapture from "@/components/RecordCapture";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { isHistoricCatalog } from "@/lib/catalogVigencia";
import { lookupCatalogSchema } from "@/services/catalogAvailability";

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

  const lookup = await lookupCatalogSchema(organizationId, catalogId);

  // URL directa de un catálogo inactivo, inexistente o fuera de alcance: pantalla propia en lugar del error genérico.
  if (lookup.status !== "ok") {
    return (
      <CatalogUnavailable
        organizationId={organizationId}
        catalogId={catalogId}
        inactiveName={lookup.status === "inactive" ? lookup.name : undefined}
      />
    );
  }

  const schema = lookup.schema;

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

      <RecordCapture
        organizationId={organizationId}
        catalogId={catalogId}
        fields={schema.fields}
        historic={isHistoricCatalog(schema.catalog)}
        autoStartField={schema.catalog.campo_fecha_inicio}
        idempotentCreate={schema.capabilities?.idempotent_create === true}
      />
    </PageContainer>
  );
}
