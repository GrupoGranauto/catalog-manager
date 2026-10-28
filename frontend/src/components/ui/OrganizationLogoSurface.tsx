import Image from "next/image";
import type { ReactNode } from "react";

// Superficie visual del logo de una organización (solo presentación). El archivo se muestra tal cual, con object-fit: contain. No se procesa ni se modifica la imagen
// (el canal alfa de un PNG lo respeta el navegador).
//   - header / identidad / vista previa (fondos claros): superficie de la paleta (primary-soft).
//   - sidebar (fondo oscuro propio): TRANSPARENTE, sin borde ni sombra; el logo se ve directamente sobre el fondo del menú.
export type LogoSurfaceVariant = "sidebar" | "header" | "identity" | "preview";

const VARIANTS: Record<LogoSurfaceVariant, string> = {
  // Compacto: se ajusta al logo (no ocupa todo el ancho del menú) y no añade relleno.
  sidebar: "h-12 w-fit max-w-[10.5rem]",
  header: "h-16 w-28 shrink-0 rounded-lg p-2 sm:w-32",
  identity: "h-32 w-full rounded-lg p-6",
  preview: "h-20 w-48 rounded-lg p-2",
};

const PALETTE_SURFACE = "border border-primary/20 bg-primary-soft";

const SURFACES: Record<LogoSurfaceVariant, string> = {
  sidebar: "",
  header: PALETTE_SURFACE,
  identity: PALETTE_SURFACE,
  preview: PALETTE_SURFACE,
};

const BASE = "flex items-center justify-center overflow-hidden";

export function LogoSurface({ variant, children }: { variant: LogoSurfaceVariant; children: ReactNode }) {
  return <span className={`${BASE} ${SURFACES[variant]} ${VARIANTS[variant]}`}>{children}</span>;
}

export default function OrganizationLogoSurface({
  src,
  alt,
  variant,
  onError,
}: {
  src: string;
  alt: string;
  variant: LogoSurfaceVariant;
  onError?: () => void;
}) {
  return (
    <LogoSurface variant={variant}>
      <Image
        src={src}
        alt={alt}
        width={160}
        height={56}
        unoptimized
        onError={onError}
        className={`h-full object-contain ${variant === "sidebar" ? "w-auto max-w-full" : "w-full"}`}
      />
    </LogoSurface>
  );
}
