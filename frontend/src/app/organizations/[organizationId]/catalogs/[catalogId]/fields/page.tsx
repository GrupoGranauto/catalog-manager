import { Columns3, Database, Plus, ShieldAlert, TableProperties } from "lucide-react";
import Link from "next/link";

import Can from "@/components/Can";
import CatalogFieldsTable from "@/components/CatalogFieldsTable";
import CatalogSubNav from "@/components/CatalogSubNav";
import CatalogUnavailable from "@/components/CatalogUnavailable";
import CreateTableButton from "@/components/CreateTableButton";
import EnableRetentionOption from "@/components/EnableRetentionOption";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import CatalogTypeBadge from "@/components/ui/CatalogTypeBadge";
import VigenciaBadge from "@/components/ui/VigenciaBadge";
import ReferenceDependencies from "@/components/ReferenceDependencies";
import VigenciaConfigPanel from "@/components/VigenciaConfigPanel";
import ObjectiveRequirementsStatus from "@/components/ui/ObjectiveRequirementsStatus";
import PageHeader from "@/components/ui/PageHeader";
import PageMeta from "@/components/ui/PageMeta";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { formulaSummary } from "@/lib/calculatedFields";
import { keyActionOf, referencesEnabled } from "@/lib/referenceFields";
import { isObjectivesCatalog } from "@/lib/catalogType";
import { createTableBlockedReason, isHistoricCatalog } from "@/lib/catalogVigencia";
import { combinedFieldProtection } from "@/lib/objectiveProtection";
import { isRedirectError } from "@/services/api";
import { settle } from "@/lib/catalogAvailability";
import { lookupCatalogSchema } from "@/services/catalogAvailability";
import { getTableStatus } from "@/services/catalogs";

interface CatalogFieldsPageProps {
  params: Promise<{
    organizationId: string;
    catalogId: string;
  }>;
}

export default async function CatalogFieldsPage({
  params,
}: CatalogFieldsPageProps) {
  const { organizationId, catalogId } = await params;

  // Esquema y estado de la tabla se piden a la vez. El estado se espera sin que su rechazo corte la espera del esquema: para un catálogo inactivo o inexistente ambos fallan y debe decidir el esquema.
  const [lookup, statusResult] = await Promise.all([
    lookupCatalogSchema(organizationId, catalogId),
    settle(getTableStatus(catalogId)),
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

  const schema = lookup.schema;
  let tableStatus: Awaited<ReturnType<typeof getTableStatus>>;

  try {
    if (!statusResult.ok) {
      throw statusResult.error;
    }

    tableStatus = statusResult.value;
  } catch (error) {
    if (isRedirectError(error)) {
      throw error;
    }

    // El backend es la autoridad: para VIEWER (solo ver y descargar) el estado de la tabla es un 403. Se muestra una pantalla funcional, no un error técnico.
    if (error instanceof Error && /Error API: 403/.test(error.message)) {
      return (
        <PageContainer narrow>
          <Card padded={false}>
            <EmptyState
              icon={ShieldAlert}
              title="No tienes acceso a esta sección."
              description="Tu rol permite consultar y descargar los registros del catálogo, pero no su configuración."
              action={
                <Link
                  href={`/organizations/${organizationId}/catalogs/${catalogId}`}
                  className={btnSecondary}
                >
                  Volver al catálogo
                </Link>
              }
            />
          </Card>
        </PageContainer>
      );
    }

    throw error;
  }

  const fields = schema.fields
    .filter((field) => field.activo)
    .sort((a, b) => a.orden - b.orden);

  const historic = isHistoricCatalog(schema.catalog);

  const newFieldHref = `/organizations/${organizationId}/catalogs/${catalogId}/fields/new`;

  const nameOf = (campoId: string) => fields.find((item) => item.campo_id === campoId)?.nombre_campo ?? campoId;

  return (
    <PageContainer>
      <BreadcrumbLabel
        labelKey={`catalog:${catalogId}`}
        label={schema.catalog.nombre}
      />

      <PageHeader
        title={`Campos de ${schema.catalog.nombre}`}
        status={
          <>
            <CatalogTypeBadge catalog={schema.catalog} />
            <VigenciaBadge catalog={schema.catalog} />
          </>
        }
        description="Define la estructura del catálogo antes de crear la tabla física."
        meta={
          <PageMeta
            items={[
              { icon: Database, label: "Tabla", value: schema.catalog.tabla_bigquery },
              {
                icon: Columns3,
                label: "Campos",
                value: `${fields.length} ${fields.length === 1 ? "campo" : "campos"}`,
              },
              {
                icon: TableProperties,
                label: "Tabla física",
                value: tableStatus.exists ? "Creada" : "Pendiente de crear",
              },
            ]}
          />
        }
        actions={
          <>
            {/* Estructura del catálogo: solo ADMIN y SUPER_ADMIN la administran; los demás roles ven el esquema en solo lectura. */}
            {fields.length > 0 && (
              <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                <CreateTableButton
                  catalogId={catalogId}
                  tableExists={tableStatus.exists}
                  variant="secondary"
                  blockedReason={createTableBlockedReason(historic, tableStatus.exists, fields)}
                />
              </Can>
            )}

            <Can organizationId={organizationId} capability="MANAGE_FIELDS">
              <Link href={newFieldHref} className={btnPrimary}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                Nuevo campo
              </Link>
            </Can>
          </>
        }
        nav={<CatalogSubNav organizationId={organizationId} catalogId={catalogId} current="fields" />}
      />

      {/* Catalogo de objetivos: cumplimiento de los campos minimos (guia, no bloqueo). Se calcula con los campos activos actuales; la proteccion de cada campo se deriva del mismo estado. */}
      {isObjectivesCatalog(schema.catalog) && <ObjectiveRequirementsStatus fields={fields} />}

      {/* Catalogo historico: clave de negocio y campos que generan nueva vigencia (editable solo antes de crear la tabla fisica). */}
      {historic && fields.length > 0 && (
        <Can organizationId={organizationId} capability="VIEW_FIELD_CONFIGURATION">
          <VigenciaConfigPanel
            catalogId={catalogId}
            tableExists={tableStatus.exists}
            canEdit
            autoStartField={schema.catalog.campo_fecha_inicio}
            fields={fields.map((field) => ({
              nombre_campo: field.nombre_campo,
              etiqueta: field.etiqueta,
              tipo: field.tipo,
              calculado: field.calculado === true,
              clave_negocio: field.clave_negocio === true,
              versionado: field.versionado === true,
            }))}
          />
        </Can>
      )}

      {fields.length === 0 ? (
        <Card padded={false}>
          <EmptyState
            icon={Columns3}
            title="Este catálogo todavía no tiene campos."
            description="Agrega los campos que definen la estructura de sus registros."
            action={
              <Can organizationId={organizationId} capability="MANAGE_FIELDS">
                <Link href={newFieldHref} className={btnPrimary}>
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Nuevo campo
                </Link>
              </Can>
            }
          />
        </Card>
      ) : (
        /* La MISMA lista se reordena (arrastrando o con las flechas) para quien administra campos: sin un panel de orden aparte ni numeros que escribir. */
        <CatalogFieldsTable
          organizationId={organizationId}
          catalogId={catalogId}
          fields={fields.map((field) => ({
            campo_id: field.campo_id,
            nombre_campo: field.nombre_campo,
            etiqueta: field.etiqueta,
            tipo: field.tipo,
            obligatorio: field.obligatorio,
            orden: field.orden,
            calculado: field.calculado === true,
            // La formula solo la reciben ADMIN y SUPER_ADMIN (VIEWER y EDITOR reciben solo `calculado`).
            formulaText: field.calculo ? formulaSummary(field.calculo, nameOf) : null,
            // CAT-LOOKUP: un campo REFERENCIA lo declara el servidor (`es_referencia`); el origen concreto solo lo ven ADMIN y SUPER_ADMIN y se consulta en la configuracion.
            referenceText: field.es_referencia ? "Referencia a otro catálogo" : null,
            protection: combinedFieldProtection(schema.catalog, fields, field),
            // CAT-LOOKUP: la llave se declara y retira desde su fila; solo con la funcion habilitada en el backend (apagada, el esquema no lo anuncia).
            keyAction: referencesEnabled(schema) ? keyActionOf(field, fields, { normalCatalog: !isObjectivesCatalog(schema.catalog), historicCatalog: historic }) : null,
          }))}
        />
      )}

      {/* Dependencias de la llave (catalogos y planes de objetivos que la usan): solo con la funcion habilitada y para quien administra el catalogo. */}
      {referencesEnabled(schema) && !isObjectivesCatalog(schema.catalog) && (
        <Can organizationId={organizationId} capability="MANAGE_CATALOG">
          <ReferenceDependencies catalogId={catalogId} />
        </Can>
      )}

      {/* «Conservar registros dados de baja» en un catalogo ya creado (irreversible): requisito de la llave de referencia. */}
      {referencesEnabled(schema) && !isObjectivesCatalog(schema.catalog) && !historic && schema.catalog.conserva_bajas !== true && !fields.some((field) => field.calculado) && (
        <Can organizationId={organizationId} capability="MANAGE_CATALOG">
          <EnableRetentionOption catalogId={catalogId} />
        </Can>
      )}
    </PageContainer>
  );
}
