import { notFound } from "next/navigation";

import EditCatalogFieldForm from "@/components/EditCatalogFieldForm";
import FieldsAccessDenied from "@/components/FieldsAccessDenied";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { typeLockOf } from "@/lib/fieldTypes";
import { fieldProtection } from "@/lib/imageProtection";
import { isRedirectError } from "@/services/api";
import { getCatalogSchema } from "@/services/catalogSchema";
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

  const schema = await getCatalogSchema(catalogId);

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
        typeLock={typeLock.lock}
        physicalType={typeLock.actual}
        fields={schema.fields.filter((item) => item.activo)}
        protection={fieldProtection(schema.catalog, schema.fields.filter((item) => item.activo), field)}
      />
    </PageContainer>
  );
}
