"use client";

import { useState } from "react";

import OrganizationLogoSurface from "@/components/ui/OrganizationLogoSurface";
import ThemedWordmark from "@/components/ui/ThemedWordmark";
import { DEFAULT_LOGO_ALT } from "@/lib/organizationLogo";
import { useOrganizationLogo } from "@/lib/useOrganizationLogo";

// Logo de la barra lateral. Sin organizacion, organizacion sin logo o cualquier error al cargarlo: el logo general de Catalog Manager (DEFAULT_LOGO).
export default function BrandLogo({
  organizationId,
  organizationName,
}: {
  organizationId: string | null;
  organizationName?: string;
}) {
  const brand = useOrganizationLogo(organizationId);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);

  if (brand.kind === "organization" && failedUrl !== brand.url) {
    return (
      <OrganizationLogoSurface
        src={brand.url}
        alt={organizationName ? `Logo de ${organizationName}` : DEFAULT_LOGO_ALT}
        variant="sidebar"
        onError={() => setFailedUrl(brand.url)}
      />
    );
  }

  // El menú lateral es negro en ambos temas: siempre la versión blanca del logotipo.
  return <ThemedWordmark className="w-40" onDark />;
}
