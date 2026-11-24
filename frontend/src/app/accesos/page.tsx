import AccessManager from "@/components/access/AccessManager";
import AddUserAction from "@/components/access/AddUserAction";
import PageContainer from "@/components/ui/PageContainer";
import PageHeader from "@/components/ui/PageHeader";

// Administración global de accesos (solo administradores). VIEWER y EDITOR no ven el menú; por URL manual la pantalla muestra «Acceso
// denegado» y el backend responde 403 en cada llamada de /access. Los datos los carga el componente cliente con el token de Firebase.
export default function AccessPage() {
  return (
    <PageContainer>
      <PageHeader
        title="Accesos"
        description="Administra los usuarios que pueden entrar a Catalog Manager y configura sus organizaciones, roles y catálogos."
        actions={<AddUserAction />}
      />

      <AccessManager />
    </PageContainer>
  );
}
