import { ArrowLeft } from "lucide-react";
import Link from "next/link";

import UserAccessDetail from "@/components/access/UserAccessDetail";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";

interface UserAccessPageProps {
  params: Promise<{ userId: string }>;
}

// Configuracion de un usuario (organizaciones, roles y catalogos). La URL lleva el `usuario_id` (nunca el correo) y la pagina carga al usuario por si misma: funciona al recargar y al abrir la URL
// directamente. Como /accesos, es solo para administradores: VIEWER y EDITOR ven «Acceso denegado» y el backend responde 403 en cada llamada de /access.
export default async function UserAccessPage({ params }: UserAccessPageProps) {
  const { userId } = await params;

  return (
    <PageContainer medium>
      <Link href="/accesos" className="inline-flex items-center gap-1.5 text-sm font-medium text-muted transition hover:text-primary">
        <ArrowLeft className="h-4 w-4" aria-hidden="true" />
        Volver a Accesos
      </Link>

      <PageHeader
        title="Configurar usuario"
        description="Administra las organizaciones, roles y catálogos asignados a este usuario."
      />

      <UserAccessDetail userId={userId} />
    </PageContainer>
  );
}
