"use client";

import Image from "next/image";
import { useState, type ReactNode } from "react";

import { logoTraits } from "@/lib/logoTransparency";

// Superficie visual del logo de una organización (solo presentación), con object-fit: contain. El archivo nunca se modifica (el canal alfa de un PNG lo respeta el navegador).
// Un logo con figura sobre fondo transparente se dibuja en blanco con un filtro CSS (lib/logoTransparency) sobre el menú oscuro y, en tema oscuro, también en tarjetas y vistas previas;
// en los demás casos, tal cual. Si la figura tiene sombreados o varios tonos, la versión blanca los conserva. Si además esa figura es clara, en tema claro las superficies claras usan debajo el fondo del menú (la imagen no cambia).
//   - header / identidad / vista previa (fondos claros): superficie de la paleta (primary-soft).
//   - sidebar (fondo oscuro propio): TRANSPARENTE, sin borde ni sombra; el logo se ve directamente sobre el fondo del menú.
//   - menu-preview: el mismo dibujo que sidebar, para la vista previa de la administración (sobre una muestra del fondo del menú).
export type LogoSurfaceVariant = "sidebar" | "menu-preview" | "header" | "identity" | "preview";

const VARIANTS: Record<LogoSurfaceVariant, string> = {
  // Compacto: se ajusta al logo (no ocupa todo el ancho del menú) y no añade relleno.
  sidebar: "h-16 w-fit max-w-[13rem]",
  "menu-preview": "h-16 w-fit max-w-[13rem]", // igual que sidebar
  header: "h-16 w-28 shrink-0 rounded-lg p-2 sm:w-32",
  identity: "h-32 w-full rounded-lg p-6",
  preview: "h-20 w-48 rounded-lg p-2",
};

const PALETTE_SURFACE = "border border-primary/20 bg-primary-soft";

const SURFACES: Record<LogoSurfaceVariant, string> = {
  sidebar: "",
  "menu-preview": "",
  header: PALETTE_SURFACE,
  identity: PALETTE_SURFACE,
  preview: PALETTE_SURFACE,
};

// Fondo para un logo claro: el del menú en tema claro; en tema oscuro la superficie de la paleta ya es oscura.
const DARK_PALETTE_SURFACE = "border border-primary/20 bg-sidebar-gradient dark:bg-primary-soft dark:bg-none";

// Versión en tonos blancos de un logo con sombreados: a gris, se aclara y se comprime el contraste, así lo oscuro queda gris claro y lo claro casi blanco.
const TONES = "[filter:grayscale(1)_brightness(1.6)_contrast(0.3)_brightness(1.5)]";
const DARK_TONES = "dark:[filter:grayscale(1)_brightness(1.6)_contrast(0.3)_brightness(1.5)]";

const BASE = "flex items-center justify-center overflow-hidden";

export function LogoSurface({ variant, dark = false, children }: { variant: LogoSurfaceVariant; dark?: boolean; children: ReactNode }) {
  const surface = dark && SURFACES[variant] ? DARK_PALETTE_SURFACE : SURFACES[variant];

  return <span className={`${BASE} ${surface} ${VARIANTS[variant]}`}>{children}</span>;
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
  // URL del logo que se decidió dibujar en blanco (y la del que pide fondo oscuro): al cambiar de logo la decisión anterior deja de valer.
  const [whiteSrc, setWhiteSrc] = useState<string | null>(null);
  const [lightSrc, setLightSrc] = useState<string | null>(null);
  const [shadedSrc, setShadedSrc] = useState<string | null>(null);
  const onDarkMenu = variant === "sidebar" || variant === "menu-preview";
  const flatWhite = onDarkMenu ? "brightness-0 invert" : "dark:brightness-0 dark:invert";
  const tonalWhite = onDarkMenu ? TONES : DARK_TONES;
  const filter = whiteSrc !== src ? "" : ` ${shadedSrc === src ? tonalWhite : flatWhite}`;

  return (
    <LogoSurface variant={variant} dark={lightSrc === src}>
      <Image
        src={src}
        alt={alt}
        width={160}
        height={56}
        unoptimized
        onError={onError}
        onLoad={(event) => {
          const traits = logoTraits(event.currentTarget);

          setWhiteSrc(traits.white ? src : null);
          setLightSrc(traits.darkSurface ? src : null);
          setShadedSrc(traits.shaded ? src : null);
        }}
        className={`h-full object-contain ${variant === "menu-preview" || variant === "sidebar" ? "w-auto max-w-full" : "w-full"}${filter}`}
      />
    </LogoSurface>
  );
}
