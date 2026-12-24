"use client";

import { useState, type ReactNode } from "react";

import OrganizationLogoSurface, { type LogoSurfaceVariant } from "@/components/ui/OrganizationLogoSurface";
import { DEFAULT_LOGO_ALT } from "@/lib/organizationLogo";
import { useOrganizationLogo } from "@/lib/useOrganizationLogo";

// Logo actual de una organización (solo lectura) sobre la superficie de la paleta. Sin logo propio o con error al cargarlo se dibuja `fallback`, igual que el Sidebar.
export default function OrganizationLogo({
  organizationId,
  organizationName,
  hasLogo,
  variant,
  fallback,
}: {
  organizationId: string;
  organizationName?: string;
  hasLogo?: boolean;
  variant: LogoSurfaceVariant;
  fallback: ReactNode;
}) {
  const brand = useOrganizationLogo(organizationId, hasLogo);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);

  if (brand.kind === "organization" && failedUrl !== brand.url) {
    return (
      <OrganizationLogoSurface
        src={brand.url}
        alt={organizationName ? `Logo de ${organizationName}` : DEFAULT_LOGO_ALT}
        variant={variant}
        onError={() => setFailedUrl(brand.url)}
      />
    );
  }

  return <>{fallback}</>;
}
