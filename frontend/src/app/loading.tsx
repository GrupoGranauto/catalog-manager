import PageLoading from "@/components/ui/PageLoading";

// Navegacion entre paginas: mientras el servidor entrega la pagina nueva se muestra el loader institucional (limite de Suspense nativo del App Router). Aplica a toda la app: listas,
// detalle, configuracion, campos, solicitudes de borrado, historial, etc.
export default function Loading() {
  return <PageLoading />;
}
