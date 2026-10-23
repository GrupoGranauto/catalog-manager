import { ShieldAlert } from "lucide-react";
import Link from "next/link";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import { btnSecondary } from "@/components/ui/buttons";

// Pantalla para quien abre a mano la administracion de Campos sin ser ADMIN ni SUPER_ADMIN (el backend responde 403: aqui solo se explica).
export default function FieldsAccessDenied({ organizationId, catalogId }: { organizationId: string; catalogId: string }) {
  return (
    <PageContainer narrow>
      <Card padded={false}>
        <EmptyState
          icon={ShieldAlert}
          title="No tienes acceso a esta sección."
          description="Tu rol permite trabajar con los registros del catálogo, pero no con su configuración."
          action={
            <Link href={`/organizations/${organizationId}/catalogs/${catalogId}`} className={btnSecondary}>
              Volver al catálogo
            </Link>
          }
        />
      </Card>
    </PageContainer>
  );
}
