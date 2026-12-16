import { Database, TableProperties } from "lucide-react";

import Can from "@/components/Can";
import CatalogSubNav from "@/components/CatalogSubNav";
import CatalogUnavailable from "@/components/CatalogUnavailable";
import CreateTableButton from "@/components/CreateTableButton";
import ExportButton from "@/components/ExportButton";
import { NewRecordButton, QuickCaptureProvider } from "@/components/QuickCapture";
import RecordsTable from "@/components/RecordsTable";
import { RecordsViewProvider } from "@/components/RecordsViewProvider";
import SavedNotice from "@/components/SavedNotice";
import CatalogUsagePing from "@/components/dashboard/CatalogUsagePing";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import CatalogTypeBadge from "@/components/ui/CatalogTypeBadge";
import EmptyState from "@/components/ui/EmptyState";
import VigenciaBadge from "@/components/ui/VigenciaBadge";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import PageMeta from "@/components/ui/PageMeta";

import { isHistoricCatalog } from "@/lib/catalogVigencia";
import { fieldFunction } from "@/lib/fieldFunction";
import { RECORDS_PAGE_SIZE } from "@/lib/recordsPaging";
import { lookupCatalogSchema } from "@/services/catalogAvailability";
import { getRecords, type RecordsResponse } from "@/services/records";
import { isRedirectError } from "@/services/api";


interface CatalogPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
  }>;
}

export default async function CatalogPage({
  params,
}: CatalogPageProps) {
  const { organizationId, catalogId } = await params;

  // Esquema y registros se piden a la vez (antes iban uno tras otro). Un error
  // de los registros se captura aparte para decidir abajo qué hacer con él; un
  // error del esquema (salvo el 404 de un catálogo no disponible) sigue yendo directo a error.tsx.
  const [lookup, recordsResult] = await Promise.all([
    lookupCatalogSchema(organizationId, catalogId),
    getRecords(catalogId, { limit: RECORDS_PAGE_SIZE }).then(
      (data) => ({ data, error: null as unknown }),
      (error: unknown) => ({ data: null as RecordsResponse | null, error })
    ),
  ]);

  // URL directa de un catálogo inactivo, inexistente o fuera de alcance: pantalla propia en lugar del error genérico (los registros ya no importan).
  if (lookup.status !== "ok") {
    return (
      <CatalogUnavailable
        organizationId={organizationId}
        catalogId={catalogId}
        inactiveName={lookup.status === "inactive" ? lookup.name : undefined}
      />
    );
  }

  const schemaResponse = lookup.schema;

  let recordsResponse: RecordsResponse | null = recordsResult.data;
  let tableMissing = false;
  let viewStale = false;

  if (recordsResult.error !== null) {
    const error = recordsResult.error;

    if (isRedirectError(error)) {
      throw error;
    }

    // Un 403 (sin permiso) no es lo mismo que "tabla no creada todavia" —
    // deja que el error.tsx de arriba lo maneje con el mensaje correcto.
    if (error instanceof Error && /Error API: 403/.test(error.message)) {
      throw error;
    }

    recordsResponse = null;

    // Un 409 no es "tabla sin crear": es la vista de campos calculados desactualizada (la
    // definicion cambio y falta "Actualizar tabla"); se distingue para no ofrecer crear una
    // tabla que ya existe.
    if (error instanceof Error && /Error API: 409/.test(error.message)) {
      viewStale = true;
    } else {
      tableMissing = true;
    }
  }

  const fields = schemaResponse.fields
    .filter((field) => field.activo)
    .sort((a, b) => a.orden - b.orden);

  const hasEstadoFields =
    fields.some((field) => fieldFunction(field) === "estatus") &&
    fields.some((field) => fieldFunction(field) === "fecha_baja");

  const tablaBigquery = schemaResponse.catalog.tabla_bigquery;
  // Catalogo con historial por vigencia: el modo sale SOLO de `modo_vigencia` de la metadata (nunca del nombre ni de las columnas tecnicas).
  const historic = isHistoricCatalog(schemaResponse.catalog);

  // La tabla de registros se dibuja cuando hay respuesta, la vista está al día y el catálogo (no histórico) ya tiene registros. Solo entonces el PageHeader lleva Exportar y la creación de registros: en el
  // estado vacío la acción principal vive en su CTA contextual (no se duplica).
  // Conservar bajas: con todos los registros de baja la tabla (y su filtro de estado) debe seguir visible.
  const retains = !historic && schemaResponse.catalog.conserva_bajas === true;
  const emptyCatalog = recordsResponse !== null && recordsResponse.total_unfiltered === 0 && !historic && !retains;
  const showTable = recordsResponse !== null && !viewStale && !emptyCatalog;

  return (
    <RecordsViewProvider>
      <QuickCaptureProvider
        organizationId={organizationId}
        catalogId={catalogId}
        catalogName={schemaResponse.catalog.nombre}
        fields={schemaResponse.fields}
        historic={historic}
        autoStartField={schemaResponse.catalog.campo_fecha_inicio}
        idempotentCreate={schemaResponse.capabilities?.idempotent_create === true}
      >
        <CatalogUsagePing organizationId={organizationId} catalogId={catalogId} />

        <BreadcrumbLabel
          labelKey={`catalog:${catalogId}`}
          label={schemaResponse.catalog.nombre}
        />

        <PageContainer>
          <SavedNotice catalogId={catalogId} />

          <PageHeader
            title={schemaResponse.catalog.nombre}
            status={
              <>
                <Badge tone="success">Activo</Badge>

                <CatalogTypeBadge catalog={schemaResponse.catalog} />

                {historic && <VigenciaBadge catalog={schemaResponse.catalog} />}
              </>
            }
            description={
              <>
                {schemaResponse.catalog.descripcion ||
                  "Administración de registros del catálogo."}

                {historic && (
                  <span className="mt-1 block text-xs text-muted">
                    Se muestra el estado actual: una fila por registro vigente hoy.
                  </span>
                )}
              </>
            }
            meta={
              <PageMeta
                items={[
                  { icon: Database, label: "Tabla", value: tablaBigquery },
                  {
                    icon: TableProperties,
                    label: "Registros",
                    value: recordsResponse ? `${recordsResponse.total_unfiltered.toLocaleString("es-MX")} registros` : null,
                  },
                ]}
              />
            }
            actions={
              showTable ? (
                <>
                  <ExportButton
                    organizationId={organizationId}
                    catalogId={catalogId}
                    catalogName={schemaResponse.catalog.nombre}
                    historic={historic}
                    retains={retains}
                    columns={fields.map((field) => ({
                      nombre_campo: field.nombre_campo,
                      etiqueta: field.etiqueta,
                      tipo: field.tipo,
                      calculado: field.calculado,
                    }))}
                  />

                  {/* VIEWER es solo lectura: crear registros se dibuja solo para quien el backend autoriza (EDITOR, ADMIN, SUPER_ADMIN). */}
                  <Can organizationId={organizationId} capability="WRITE_RECORDS">
                    <NewRecordButton organizationId={organizationId} catalogId={catalogId} />
                  </Can>
                </>
              ) : undefined
            }
            nav={<CatalogSubNav organizationId={organizationId} catalogId={catalogId} current="records" />}
          />

          <Card padded={false} className="overflow-hidden">
            {viewStale ? (
              <EmptyState
                icon={Database}
                title={historic ? "La vista del estado vigente no está al día." : "Los campos calculados no están al día."}
                description={
                  <>
                    {historic
                      ? "La vista del estado vigente debe actualizarse antes de mostrar los registros. "
                      : "La definición de los campos cambió y la tabla debe actualizarse antes de mostrar los registros. "}
                    Un administrador puede usar «Actualizar tabla».
                  </>
                }
                action={
                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <CreateTableButton catalogId={catalogId} tableExists />
                  </Can>
                }
              />
            ) : tableMissing ? (
              <EmptyState
                icon={Database}
                title="El catálogo todavía no está inicializado."
                description={
                  <>
                    Este catálogo aún no está listo para guardar registros. Un
                    administrador puede inicializarlo.
                  </>
                }
                action={
                  <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                    <CreateTableButton catalogId={catalogId} tableExists={false} />
                  </Can>
                }
              />
            ) : recordsResponse && emptyCatalog ? (
              <EmptyState
                icon={TableProperties}
                title="Este catálogo todavía no tiene registros."
                description="Agrega el primero o importa varios desde un archivo."
                action={
                  <Can organizationId={organizationId} capability="WRITE_RECORDS">
                    <NewRecordButton organizationId={organizationId} catalogId={catalogId} />
                  </Can>
                }
              />
            ) : recordsResponse ? (
              <RecordsTable
                organizationId={organizationId}
                catalogId={catalogId}
                fields={fields}
                initialRecords={recordsResponse.data}
                initialTotal={recordsResponse.total}
                pageSize={RECORDS_PAGE_SIZE}
                hasEstadoFields={hasEstadoFields && !historic}
                historic={historic}
                retains={retains}
              />
            ) : null}
          </Card>
        </PageContainer>
      </QuickCaptureProvider>
    </RecordsViewProvider>
  );
}
