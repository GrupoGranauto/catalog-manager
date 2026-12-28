import CatalogUnavailable from "@/components/CatalogUnavailable";
import FieldsAccessDenied from "@/components/FieldsAccessDenied";
import NewCatalogFieldForm from "@/components/NewCatalogFieldForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import CatalogTypeBadge from "@/components/ui/CatalogTypeBadge";
import PageHeader from "@/components/ui/PageHeader";
import { isRedirectError } from "@/services/api";
import { referencesEnabled } from "@/lib/referenceFields";
import { lookupCatalogSchema } from "@/services/catalogAvailability";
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

  return (
    <PageContainer>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title="Nuevo campo"
        description={
          <span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1">
            {schema.catalog.nombre}
            <CatalogTypeBadge catalog={schema.catalog} />
          </span>
        }
      />

      <NewCatalogFieldForm
        organizationId={organizationId}
        catalogId={catalogId}
        catalogType={schema.catalog.tipo_catalogo}
        fields={schema.fields.filter((field) => field.activo)}
        references={referencesEnabled(schema)}
      />
    </PageContainer>
  );
}
