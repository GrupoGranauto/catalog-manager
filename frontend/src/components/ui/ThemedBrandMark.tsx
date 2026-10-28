import Image from "next/image";

// Isotipo oficial de Auto Insights (public/brand), sin texto ni caja. Morado sobre fondos claros, blanco sobre oscuros. Se dibujan los dos y CSS (variante dark:) muestra uno: sin depender
// de JavaScript ni de esperar al tema, así no hay parpadeo al recargar (mismo patrón que ThemedWordmark). `onDark`: superficie siempre oscura (el menú lateral, negro en ambos temas):
// solo la versión blanca.
export default function ThemedBrandMark({ className = "w-9", onDark = false }: { className?: string; onDark?: boolean }) {
  if (onDark) {
    return (
      <Image
        src="/brand/auto-insights-icon-white.png"
        alt="Auto Insights"
        width={512}
        height={452}
        unoptimized
        priority
        className={`h-auto ${className}`}
      />
    );
  }

  return (
    <>
      <Image
        src="/brand/auto-insights-icon-purple.png"
        alt="Auto Insights"
        width={512}
        height={452}
        unoptimized
        priority
        className={`h-auto ${className} dark:hidden`}
      />
      <Image
        src="/brand/auto-insights-icon-white.png"
        alt="Auto Insights"
        width={512}
        height={452}
        unoptimized
        priority
        className={`hidden h-auto ${className} dark:block`}
      />
    </>
  );
}
