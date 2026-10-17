import { notFound } from "next/navigation";

import EditCatalogFieldForm from "@/components/EditCatalogFieldForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { getCatalogSchema } from "@/services/catalogSchema";

interface EditCatalogFieldPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
    campoId: string;
  }>;
}

export default async function EditCatalogFieldPage({
  params,
}: EditCatalogFieldPageProps) {
  const { organizationId, catalogId, campoId } = await params;

  const schema = await getCatalogSchema(catalogId);

  const field = schema.fields.find(
    (item) => item.campo_id === campoId
  );

  if (!field) {
    notFound();
  }

  return (
    <PageContainer narrow>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title="Editar campo"
        description={`${schema.catalog.nombre} · ${field.nombre_campo}`}
      />

      <EditCatalogFieldForm
        organizationId={organizationId}
        catalogId={catalogId}
        field={field}
      />
    </PageContainer>
  );
}
