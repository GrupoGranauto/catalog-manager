import AccessManager from "@/components/access/AccessManager";
import AddUserAction from "@/components/access/AddUserAction";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";
import { ESTADOS } from "@/lib/accessAdmin";

// Administración global de accesos (solo administradores). VIEWER y EDITOR no ven el menú; por URL manual la pantalla muestra «Acceso
// denegado» y el backend responde 403 en cada llamada de /access. Los datos los carga el componente cliente con el token de Firebase.
export default async function AccessPage({ searchParams }: { searchParams: Promise<{ estado?: string | string[] }> }) {
  // Los indicadores del resumen enlazan con `?estado=activo|inactivo`; cualquier otro valor se ignora.
  const { estado } = await searchParams;
  const requested = Array.isArray(estado) ? estado[0] : estado;
  const initialEstado = ESTADOS.some((item) => item.value === requested) ? (requested as string) : "";

  return (
    <PageContainer>
      <PageHeader
        title="Accesos"
        description="Administra los usuarios que pueden entrar a Catalog Manager y configura sus organizaciones, roles y catálogos."
        actions={<AddUserAction />}
      />

      <AccessManager initialEstado={initialEstado} />
    </PageContainer>
  );
}
