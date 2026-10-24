import Image from "next/image";
import type { ReactNode } from "react";

// Superficie visual del logo de una organización (solo presentación). El archivo se muestra tal cual, con object-fit: contain, sobre una superficie de la paleta
// (primary-soft): un PNG/WEBP transparente se integra con la interfaz en lugar de verse dentro de una caja blanca. No se procesa ni se modifica la imagen.
export type LogoSurfaceVariant = "sidebar" | "header" | "identity" | "preview";

const VARIANTS: Record<LogoSurfaceVariant, string> = {
  sidebar: "h-16 w-full rounded-lg px-3 py-2",
  header: "h-16 w-28 shrink-0 rounded-xl p-2 sm:w-32",
  identity: "h-32 w-full rounded-xl p-6",
  preview: "h-20 w-48 rounded-lg p-2",
};

const BASE = "flex items-center justify-center overflow-hidden border border-primary/20 bg-primary-soft";

export function LogoSurface({ variant, children }: { variant: LogoSurfaceVariant; children: ReactNode }) {
  return <span className={`${BASE} ${VARIANTS[variant]}`}>{children}</span>;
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
        className="h-full w-full object-contain"
      />
    </LogoSurface>
  );
}
