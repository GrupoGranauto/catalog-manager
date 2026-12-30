import CatalogUnavailable from "@/components/CatalogUnavailable";
import DynamicRecordForm from "@/components/DynamicRecordForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { isHistoricCatalog } from "@/lib/catalogVigencia";
import { settle } from "@/lib/catalogAvailability";
import { recordSurface } from "@/lib/recordSurface";
import { lookupCatalogSchema } from "@/services/catalogAvailability";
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

  // El registro se espera sin que su rechazo corte la espera del esquema: para un catálogo inactivo o inexistente ambos fallan (404) y debe decidir el esquema.
  const [lookup, recordResult] =
    await Promise.all([
      lookupCatalogSchema(organizationId, catalogId),
      settle(
        getRecord(
          catalogId,
          registroId
        )
      ),
    ]);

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

  if (!recordResult.ok) {
    throw recordResult.error;
  }

  const schema = lookup.schema;
  const record = recordResult.value;
  const surface = recordSurface(schema.fields);

  return (
    <PageContainer>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title={isHistoricCatalog(schema.catalog) ? "Corregir versión" : "Editar registro"}
        description={schema.catalog.nombre}
      />

      <div className={surface.className} data-record-surface={surface.kind}>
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
          autoStartField={schema.catalog.campo_fecha_inicio}
        />
      </div>
    </PageContainer>
  );
}
