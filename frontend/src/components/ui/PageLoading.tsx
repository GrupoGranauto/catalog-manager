import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";

interface PageLoadingProps {
  // Mensaje del proceso. Por omision: «Cargando…».
  label?: string;
}

// Estado de carga de una pagina completa (navegacion): loader institucional centrado en el area de contenido, con el menu y la barra superior ya en pantalla. Lo muestra Next mientras el
// servidor entrega la pagina nueva (loading.tsx = limite de Suspense): refleja la navegacion REAL, no un temporizador. `ai-delayed-appear` solo evita el parpadeo cuando la pagina llega al
// instante (aparece con un fundido breve si la espera se nota); no simula progreso.
export default function PageLoading({ label = "Cargando…" }: PageLoadingProps) {
  return (
    <main className="flex min-h-[60vh] items-center justify-center px-6 py-16" aria-busy="true">
      <div className="ai-delayed-appear">
        <AutoInsightsLoader size="lg" label={label} />
      </div>
    </main>
  );
}
