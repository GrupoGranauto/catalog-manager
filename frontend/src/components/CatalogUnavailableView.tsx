import { Archive, SearchX } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import { btnSecondary } from "@/components/ui/buttons";

// Presentacion de CatalogUnavailable (sin contexto de sesion ni de shell, para poder renderizarla en pruebas). Ver components/CatalogUnavailable.tsx.
export default function CatalogUnavailableView({
  organizationId,
  inactiveName,
  reactivateAction,
}: {
  organizationId: string;
  // Solo cuando el catalogo esta inactivo y el usuario puede verlo.
  inactiveName?: string;
  // Accion de reactivar ya resuelta por quien llama (visible solo para quien administra el catalogo).
  reactivateAction?: ReactNode;
}) {
  const organizationHref = `/organizations/${organizationId}`;

  if (inactiveName !== undefined) {
    return (
      <PageContainer narrow>
        <Card padded={false}>
          <EmptyState
            icon={Archive}
            titleAs="h1"
            title="Este catálogo está inactivo."
            description={
              <>
                «{inactiveName}» está desactivado, por eso no se puede abrir. Vuelve a la organización para consultar los catálogos activos o reactívalo si tienes permisos.
              </>
            }
            action={
              <div className="flex flex-wrap items-center justify-center gap-3">
                {reactivateAction}

                <Link href={`${organizationHref}/catalogs/inactive`} className={btnSecondary}>
                  Ver catálogos inactivos
                </Link>

                <Link href={organizationHref} className={btnSecondary}>
                  Volver a la organización
                </Link>
              </div>
            }
          />
        </Card>
      </PageContainer>
    );
  }

  return (
    <PageContainer narrow>
      <Card padded={false}>
        <EmptyState
          icon={SearchX}
          titleAs="h1"
          title="No se encontró este catálogo."
          description="Puede que ya no exista o que no tengas acceso a él."
          action={
            <Link href={organizationHref} className={btnSecondary}>
              Volver a la organización
            </Link>
          }
        />
      </Card>
    </PageContainer>
  );
}
