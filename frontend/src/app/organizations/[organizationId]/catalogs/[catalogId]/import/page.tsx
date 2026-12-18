import CatalogSubNav from "@/components/CatalogSubNav";
import CatalogUnavailable from "@/components/CatalogUnavailable";
import ImportRecordsForm from "@/components/ImportRecordsForm";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import Badge from "@/components/ui/Badge";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import SectionCard from "@/components/ui/SectionCard";
import { calculatedFieldsOf, importableFields } from "@/lib/calculatedFields";
import { isHistoricCatalog } from "@/lib/catalogVigencia";
import { lookupCatalogSchema } from "@/services/catalogAvailability";

interface ImportRecordsPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
  }>;
}

export default async function ImportRecordsPage({
  params,
}: ImportRecordsPageProps) {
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

  const activeFields = schema.fields
    .filter((field) => field.activo)
    .sort((a, b) => a.orden - b.orden);

  // Los campos calculados no son de entrada: no van en las columnas esperadas, ni en la plantilla, ni pueden ser clave de duplicados.
  const fields = importableFields(activeFields);
  const calculated = calculatedFieldsOf(activeFields);

  const namingField = (schema.catalog.campo_nombre_imagen || "").toUpperCase();

  const isOptional = (field: (typeof fields)[number]) =>
    field.tipo.toUpperCase() === "IMAGEN" ||
    (namingField !== "" && field.nombre_campo.toUpperCase() === namingField);

  const historic = isHistoricCatalog(schema.catalog);

  const requiredCount = fields.filter((field) => !isOptional(field)).length;

  return (
    <PageContainer medium>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title="Importar registros"
        description={`Carga varios registros de ${schema.catalog.nombre} desde un archivo.`}
        nav={<CatalogSubNav organizationId={organizationId} catalogId={catalogId} current="import" />}
      />

      <ImportRecordsForm
        organizationId={organizationId}
        catalogId={catalogId}
        catalogName={schema.catalog.nombre}
        keyOptions={fields
          .filter((field) => !isOptional(field))
          .map((field) => ({
            nombre_campo: field.nombre_campo,
            etiqueta: field.etiqueta,
          }))}
        historic={historic}
        autoStartField={schema.catalog.campo_fecha_inicio}
        calculatedFields={calculated.map((field) => ({
          nombre_campo: field.nombre_campo,
          etiqueta: field.etiqueta,
        }))}
      >
        <SectionCard
          title="1. Revisa las columnas esperadas"
          description={`Campos capturables de este catálogo (${requiredCount}). Las columnas pueden venir en cualquier orden y con otros nombres: las asignas después de subir el archivo.`}
        >
          <ol className="flex flex-wrap gap-2">
            {fields
              .filter((field) => !isOptional(field))
              .map((field, index) => (
                <li key={field.campo_id}>
                  <Badge tone="primary" className="gap-1">
                    {index + 1}. {field.nombre_campo}
                    <span className="font-normal text-muted">
                      ({field.tipo}
                      {field.es_referencia ? " · llave de otro catálogo" : ""})
                    </span>
                  </Badge>
                </li>
              ))}
          </ol>

          {fields.some(isOptional) && (
            <p className="mt-3 text-xs text-muted">
              Campos que puedes omitir (se llenan después desde la app):{" "}
              {fields
                .filter(isOptional)
                .map((field) => field.nombre_campo)
                .join(", ")}
              .
            </p>
          )}

          <p className="mt-3 text-xs text-muted">
            {historic
              ? "Cada fila crea un registro nuevo; la clave de negocio de cada fila debe ser única en el archivo y no existir todavía en el catálogo."
              : "Las filas nuevas se agregan al final del catálogo. Para evitar duplicados, elige abajo el campo que identifica a cada registro."}
          </p>
        </SectionCard>
      </ImportRecordsForm>
    </PageContainer>
  );
}
