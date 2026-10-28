"use client";

import { useLayoutEffect, useRef } from "react";

import { initialsOf } from "@/lib/sidebarMenu";
import { resolveIconColors, type OrganizationColors } from "@/lib/orgColors";

type AvatarSize = "sm" | "md" | "lg";

const SIZES: Record<AvatarSize, string> = {
  sm: "h-10 w-10 rounded-lg text-sm",
  md: "h-12 w-12 rounded-lg text-base",
  lg: "h-16 w-16 rounded-lg text-xl",
};

// Avatar de organización: iniciales sobre los colores que la organización configuró (fondo y letras, independientes; se respetan igual en tema claro y oscuro).
// ÚNICO componente de avatar: tarjetas de Organizaciones, menú lateral contraído y vista previa de Apariencia lo usan.
//
// Los colores se aplican con CSSOM (ref), no con un atributo style=: la CSP de producción bloquea los style= del HTML del servidor. Mientras tanto se dibuja con los colores
// predeterminados de la paleta (clases), así que no hay un instante sin fondo.
export default function OrgAvatar({
  organization,
  size = "md",
}: {
  organization: { nombre: string } & OrganizationColors;
  size?: AvatarSize;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const colors = resolveIconColors(organization);

  useLayoutEffect(() => {
    const element = ref.current;

    if (element) {
      element.style.backgroundColor = colors.background;
      element.style.color = colors.text;
    }
  }, [colors.background, colors.text]);

  return (
    <span
      ref={ref}
      aria-hidden="true"
      data-icon-background={colors.background}
      data-icon-text={colors.text}
      className={`flex shrink-0 items-center justify-center bg-primary-soft font-bold text-primary ${SIZES[size]}`}
    >
      {initialsOf(organization.nombre)}
    </span>
  );
}
