import FieldsAccessDenied from "@/components/FieldsAccessDenied";
import NewCatalogFieldForm from "@/components/NewCatalogFieldForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { isRedirectError } from "@/services/api";
import { getCatalogSchema } from "@/services/catalogSchema";
import { getTableStatus } from "@/services/catalogs";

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

  // Administrar campos es de ADMIN y SUPER_ADMIN: el backend responde 403 a VIEWER y EDITOR (table-status exige MANAGE_FIELDS) y aqui se muestra una pantalla funcional.
  try {
    await getTableStatus(catalogId);
  } catch (error) {
    if (isRedirectError(error)) {
      throw error;
    }

    if (error instanceof Error && /Error API: 403/.test(error.message)) {
      return <FieldsAccessDenied organizationId={organizationId} catalogId={catalogId} />;
    }

    throw error;
  }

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
        fields={schema.fields.filter((field) => field.activo)}
      />
    </PageContainer>
  );
}
