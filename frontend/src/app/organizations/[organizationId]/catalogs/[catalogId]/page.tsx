import { Columns3, Database, Plus, TableProperties, Upload } from "lucide-react";
import Link from "next/link";

import Can from "@/components/Can";
import CatalogUnavailable from "@/components/CatalogUnavailable";
import CreateTableButton from "@/components/CreateTableButton";
import ExportButton from "@/components/ExportButton";
import RecordsTable from "@/components/RecordsTable";
import { RecordsViewProvider } from "@/components/RecordsViewProvider";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import VigenciaBadge from "@/components/ui/VigenciaBadge";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";

import { isHistoricCatalog } from "@/lib/catalogVigencia";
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
    fields.some((field) => field.nombre_campo === "ESTATUS") &&
    fields.some((field) => field.nombre_campo === "FECHA_BAJA");

  const tablaBigquery = schemaResponse.catalog.tabla_bigquery;
  // Catalogo con historial por vigencia: el modo sale SOLO de `modo_vigencia` de la metadata (nunca del nombre ni de las columnas tecnicas).
  const historic = isHistoricCatalog(schemaResponse.catalog);

  return (
    <RecordsViewProvider>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schemaResponse.catalog.nombre}
      />

      <PageContainer>
        <PageHeader
          title={schemaResponse.catalog.nombre}
          description={
            <>
              {schemaResponse.catalog.descripcion ||
                "Administración de registros del catálogo."}

              {historic && (
                <span className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted/90">
                  <VigenciaBadge catalog={schemaResponse.catalog} />
                  Se muestra el estado actual: una fila por registro vigente hoy.
                </span>
              )}

              {(tablaBigquery || recordsResponse) && (
                <span className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted/90">
                  {tablaBigquery && (
                    <span className="inline-flex items-center gap-1.5">
                      <Database className="h-3.5 w-3.5" aria-hidden="true" />
                      Tabla: {tablaBigquery}
                    </span>
                  )}

                  {recordsResponse && (
                    <span className="inline-flex items-center gap-1.5">
                      <TableProperties
                        className="h-3.5 w-3.5"
                        aria-hidden="true"
                      />
                      {recordsResponse.total_unfiltered.toLocaleString("es-MX")}{" "}
                      registros
                    </span>
                  )}
                </span>
              )}
            </>
          }
          actions={
            <>
              {!tableMissing && !viewStale && (
                <ExportButton
                  catalogId={catalogId}
                  catalogName={schemaResponse.catalog.nombre}
                  historic={historic}
                  columns={fields.map((field) => ({
                    nombre_campo: field.nombre_campo,
                    etiqueta: field.etiqueta,
                    tipo: field.tipo,
                    calculado: field.calculado,
                  }))}
                />
              )}

              {/* Campos es configuración del catálogo: VIEWER solo ve y descarga los datos. */}
              <Can organizationId={organizationId} capability="VIEW_FIELD_CONFIGURATION">
                <Link
                  href={`/organizations/${organizationId}/catalogs/${catalogId}/fields`}
                  className={btnSecondary}
                >
                  <Columns3 className="h-4 w-4" aria-hidden="true" />
                  Campos
                </Link>
              </Can>

              {/* VIEWER es solo lectura: importar y crear registros se dibujan solo para quien el backend autoriza (EDITOR, ADMIN, SUPER_ADMIN). */}
              {!tableMissing && !viewStale && (
                <Can organizationId={organizationId} capability="IMPORT_RECORDS">
                  <Link
                    href={`/organizations/${organizationId}/catalogs/${catalogId}/import`}
                    className={btnSecondary}
                  >
                    <Upload className="h-4 w-4" aria-hidden="true" />
                    Importar
                  </Link>
                </Can>
              )}

              {!tableMissing && !viewStale && (
                <Can organizationId={organizationId} capability="WRITE_RECORDS">
                  <Link
                    href={`/organizations/${organizationId}/catalogs/${catalogId}/new`}
                    className={btnPrimary}
                  >
                    <Plus className="h-4 w-4" aria-hidden="true" />
                    Nuevo registro
                  </Link>
                </Can>
              )}
            </>
          }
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
          ) : recordsResponse && recordsResponse.total_unfiltered === 0 && !historic ? (
            <EmptyState
              icon={TableProperties}
              title="Este catálogo todavía no tiene registros."
              description="Agrega el primero o importa varios desde un archivo."
              action={
                <Can organizationId={organizationId} capability="WRITE_RECORDS">
                  <Link
                    href={`/organizations/${organizationId}/catalogs/${catalogId}/new`}
                    className={btnPrimary}
                  >
                    <Plus className="h-4 w-4" aria-hidden="true" />
                    Nuevo registro
                  </Link>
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
            />
          ) : null}
        </Card>
      </PageContainer>
    </RecordsViewProvider>
  );
}
