import { ShieldAlert } from "lucide-react";
import Link from "next/link";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import { btnSecondary } from "@/components/ui/buttons";

// Destino de un 403 de recurso (catálogo no asignado, otra organización, rol insuficiente). La sesión sigue válida: aquí no se cierra.
// El 403 de acceso a la plataforma (ACCESS_NOT_AUTHORIZED) no llega aquí: ese envía a /login.
export default function AccessDeniedPage() {
  return (
    <PageContainer narrow>
      <Card padded={false}>
        <EmptyState
          icon={ShieldAlert}
          title="Acceso denegado"
          description="No tienes acceso a este contenido. Si lo necesitas, pide a un administrador que te lo asigne."
          action={
            <Link href="/" className={btnSecondary}>
              Volver a organizaciones
            </Link>
          }
        />
      </Card>
    </PageContainer>
  );
}