import Image from "next/image";

interface WordmarkProps {
  // "light": versión blanca para fondos oscuros. "dark": versión morada para fondos claros.
  tone?: "light" | "dark";
  // Controla el ancho con clases de Tailwind (p. ej. "w-40"); la altura es automática.
  className?: string;
}

// Logotipo oficial Auto Insights by Grupo Gran Auto (public/brand).
export default function Wordmark({
  tone = "light",
  className = "w-40",
}: WordmarkProps) {
  return (
    <Image
      src={
        tone === "light"
          ? "/brand/auto-insights-logo-white.png"
          : "/brand/auto-insights-logo-purple.png"
      }
      alt="Auto Insights by Grupo Gran Auto"
      width={1400}
      height={251}
      unoptimized
      priority
      className={`h-auto ${className}`}
    />
  );
}
