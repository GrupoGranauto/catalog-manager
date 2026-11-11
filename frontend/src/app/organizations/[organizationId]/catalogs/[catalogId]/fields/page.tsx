import { Columns3, Pencil, Plus, ShieldAlert } from "lucide-react";
import Link from "next/link";

import Can from "@/components/Can";
import CreateTableButton from "@/components/CreateTableButton";
import DeleteCatalogFieldButton from "@/components/DeleteCatalogFieldButton";
import FieldOrderPanel from "@/components/FieldOrderPanel";
import { BreadcrumbLabel } from "@/components/shell/ShellContext";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import CalculatedBadge from "@/components/ui/CalculatedBadge";
import FieldTypeBadge from "@/components/ui/FieldTypeBadge";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { formulaSummary } from "@/lib/calculatedFields";
import { FieldProtectionBadge } from "@/components/ui/FieldProtection";
import { fieldProtection, isDeleteProtected } from "@/lib/imageProtection";
import { isRedirectError } from "@/services/api";
import {
  tableClass,
  tbodyClass,
  tdClass,
  tdMutedClass,
  theadClass,
  thClass,
  trClass,
} from "@/components/ui/table";
import { getCatalogSchema } from "@/services/catalogSchema";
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

  let schema: Awaited<ReturnType<typeof getCatalogSchema>>;
  let tableStatus: Awaited<ReturnType<typeof getTableStatus>>;

  try {
    [schema, tableStatus] = await Promise.all([
      getCatalogSchema(catalogId),
      getTableStatus(catalogId),
    ]);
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
        description="Define la estructura del catálogo antes de crear la tabla física."
        actions={
          <>
            {/* Estructura del catálogo: solo ADMIN y SUPER_ADMIN la administran; los demás roles ven el esquema en solo lectura. */}
            {fields.length > 0 && (
              <Can organizationId={organizationId} capability="MANAGE_CATALOG">
                <CreateTableButton
                  catalogId={catalogId}
                  tableExists={tableStatus.exists}
                  variant="secondary"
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
      />

      {/* El orden de los campos existentes se administra con MANAGE_FIELDS (el backend lo exige igual). Solo tiene sentido con dos o mas campos. */}
      {fields.length > 1 && (
        <Can organizationId={organizationId} capability="MANAGE_FIELDS">
          <FieldOrderPanel
            catalogId={catalogId}
            fields={fields.map((field) => ({ campo_id: field.campo_id, nombre_campo: field.nombre_campo, etiqueta: field.etiqueta, orden: field.orden }))}
          />
        </Can>
      )}

      <Card padded={false} className="overflow-hidden">
        {fields.length === 0 ? (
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
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead className={theadClass}>
                <tr>
                  <th className={thClass}>Orden</th>
                  <th className={thClass}>Campo</th>
                  <th className={thClass}>Etiqueta</th>
                  <th className={thClass}>Tipo</th>
                  <th className={thClass}>Obligatorio</th>
                  <Can organizationId={organizationId} capability="MANAGE_FIELDS">
                    <th className={thClass}>Acciones</th>
                  </Can>
                </tr>
              </thead>

              <tbody className={tbodyClass}>
                {fields.map((field) => (
                  <tr key={field.campo_id} className={trClass}>
                    <td className={tdMutedClass}>{field.orden}</td>
                    <td className={`${tdClass} font-medium`}>
                      {field.nombre_campo}

                      {/* Senal visual de un campo protegido (no se puede eliminar); solo representa la proteccion que el backend ya aplica. */}
                      {(() => {
                        const protection = fieldProtection(schema.catalog, fields, field);

                        return protection ? (
                          <span className="ml-2 align-middle">
                            <FieldProtectionBadge protection={protection} />
                          </span>
                        ) : null;
                      })()}

                      {/* La formula solo la reciben ADMIN y SUPER_ADMIN (VIEWER y EDITOR reciben solo `calculado`). */}
                      {field.calculo && (
                        <span className="block text-xs font-normal text-muted">
                          {formulaSummary(field.calculo, nameOf)}
                        </span>
                      )}
                    </td>
                    <td className={tdMutedClass}>{field.etiqueta}</td>
                    <td className={tdClass}>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <FieldTypeBadge tipo={field.tipo} />
                        {field.calculado && <CalculatedBadge />}
                      </div>
                    </td>
                    <td className={tdClass}>
                      <Badge tone={field.obligatorio ? "primary" : "neutral"}>
                        {field.obligatorio ? "Sí" : "No"}
                      </Badge>
                    </td>
                    <Can organizationId={organizationId} capability="MANAGE_FIELDS">
                    <td className={tdClass}>
                      <div className="flex items-center gap-1.5">
                        <Link
                          href={`/organizations/${organizationId}/catalogs/${catalogId}/fields/${field.campo_id}/edit`}
                          title="Editar campo"
                          aria-label="Editar campo"
                          className="inline-flex h-8 min-w-8 items-center justify-center gap-1.5 rounded-lg border border-line px-2 text-xs font-semibold text-primary transition hover:border-primary/40 hover:bg-primary-soft lg:px-3"
                        >
                          <Pencil className="h-4 w-4" aria-hidden="true" />
                          <span className="hidden lg:inline">Editar</span>
                        </Link>

                        {/* El campo sigue visible; solo se oculta la accion que el backend rechazaria (ultimo IMAGEN o campo de nombre de imagen). */}
                        {!isDeleteProtected(schema.catalog, fields, field) && (
                          <DeleteCatalogFieldButton
                            catalogId={catalogId}
                            campoId={field.campo_id}
                          />
                        )}
                      </div>
                    </td>
                    </Can>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </PageContainer>
  );
}
