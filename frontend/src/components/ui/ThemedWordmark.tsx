import Wordmark from "@/components/ui/Wordmark";

// Logotipo de Catalog Manager según el tema: morado sobre fondos claros, blanco sobre oscuros. Se dibujan los dos y CSS (variante dark:) muestra uno: sin depender de JavaScript
// ni de esperar al tema, así no hay parpadeo al recargar. `onDark`: superficie siempre oscura (el menú lateral, negro en ambos temas): solo la versión blanca.
export default function ThemedWordmark({ className = "w-40", onDark = false }: { className?: string; onDark?: boolean }) {
  if (onDark) {
    return <Wordmark tone="light" className={className} />;
  }

  return (
    <>
      <Wordmark tone="dark" className={`${className} dark:hidden`} />
      <Wordmark tone="light" className={`${className} hidden dark:block`} />
    </>
  );
}
