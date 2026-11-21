import { notFound } from "next/navigation";

import CatalogUnavailable from "@/components/CatalogUnavailable";
import EditCatalogFieldForm from "@/components/EditCatalogFieldForm";
import FieldsAccessDenied from "@/components/FieldsAccessDenied";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import CatalogTypeBadge from "@/components/ui/CatalogTypeBadge";
import PageHeader from "@/components/ui/PageHeader";
import { typeLockOf } from "@/lib/fieldTypes";
import { combinedFieldProtection } from "@/lib/objectiveProtection";
import { isRedirectError } from "@/services/api";
import { lookupCatalogSchema } from "@/services/catalogAvailability";
import { getTableStatus } from "@/services/catalogs";
import type { TableSyncStatus } from "@/lib/tableSync";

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

  // Administrar campos es de ADMIN y SUPER_ADMIN: VIEWER y EDITOR reciben 403 del backend y aqui una pantalla funcional. El mismo dato dice si el tipo del campo ya esta bloqueado.
  let status: TableSyncStatus;

  try {
    status = await getTableStatus(catalogId);
  } catch (error) {
    if (isRedirectError(error)) {
      throw error;
    }

    if (error instanceof Error && /Error API: 403/.test(error.message)) {
      return <FieldsAccessDenied organizationId={organizationId} catalogId={catalogId} />;
    }

    throw error;
  }

  const field = schema.fields.find(
    (item) => item.campo_id === campoId
  );

  if (!field) {
    notFound();
  }

  const typeLock = typeLockOf(field.nombre_campo, status);

  return (
    <PageContainer medium>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title="Editar campo"
        description={
          <span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1">
            {`${schema.catalog.nombre} · ${field.nombre_campo}`}
            <CatalogTypeBadge catalog={schema.catalog} />
          </span>
        }
      />

      <EditCatalogFieldForm
        organizationId={organizationId}
        catalogId={catalogId}
        catalogType={schema.catalog.tipo_catalogo}
        field={field}
        typeLock={typeLock.lock}
        physicalType={typeLock.actual}
        fields={schema.fields.filter((item) => item.activo)}
        protection={combinedFieldProtection(schema.catalog, schema.fields.filter((item) => item.activo), field)}
      />
    </PageContainer>
  );
}
