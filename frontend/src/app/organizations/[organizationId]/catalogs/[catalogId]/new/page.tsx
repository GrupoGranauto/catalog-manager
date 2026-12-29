import { redirect } from "next/navigation";

import CatalogUnavailable from "@/components/CatalogUnavailable";
import RecordCapture from "@/components/RecordCapture";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { isHistoricCatalog } from "@/lib/catalogVigencia";
import { safeReturnTo } from "@/lib/returnTo";
import { lookupCatalogSchema } from "@/services/catalogAvailability";
import { getCatalogs } from "@/services/catalogs";

interface NewRecordPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
  }>;
  // `volver`: pantalla desde la que se pidio el alta (resumen, listado o catalogo).
  searchParams: Promise<{ volver?: string | string[] }>;
}

export default async function NewRecordPage({
  params,
  searchParams,
}: NewRecordPageProps) {
  const { organizationId, catalogId } =
    await params;
  const returnTo = safeReturnTo((await searchParams).volver, organizationId);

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

  // URL directa sin permiso de captura o sin tabla válida: el catálogo explica su estado; el alta no se dibuja (el backend la rechaza igualmente).
  const listing = await getCatalogs(organizationId, true, true);

  if (!listing.data.some((catalog) => catalog.catalogo_id === catalogId && catalog.puede_capturar === true)) {
    redirect(`/organizations/${organizationId}/catalogs/${catalogId}`);
  }

  // Superficie de trabajo (AI DS, sección 21): la tarjeta se dimensiona según su contenido y se alinea a la izquierda. Formulario corto (hasta 6 campos de datos): 720 px; extenso: hasta 960 px.
  const dataFieldCount = schema.fields.filter((field) => field.tipo.toUpperCase() !== "IMAGEN").length;
  const surfaceWidth = dataFieldCount <= 6 ? "max-w-180" : "max-w-240";

  return (
    <PageContainer>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title="Nuevo registro"
        description={schema.catalog.nombre}
      />

      <div className={surfaceWidth} data-record-surface={dataFieldCount <= 6 ? "narrow" : "work"}>
        <RecordCapture
          organizationId={organizationId}
          catalogId={catalogId}
          fields={schema.fields}
          historic={isHistoricCatalog(schema.catalog)}
          autoStartField={schema.catalog.campo_fecha_inicio}
          idempotentCreate={schema.capabilities?.idempotent_create === true}
          returnTo={returnTo}
          imageDeferred={schema.capabilities?.image_create_deferred === true}
        />
      </div>
    </PageContainer>
  );
}
