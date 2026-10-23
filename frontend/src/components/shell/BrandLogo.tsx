"use client";

import Image from "next/image";
import { useState } from "react";

import Wordmark from "@/components/ui/Wordmark";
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
      <span className="flex h-14 w-40 items-center rounded-lg bg-white/95 px-2 py-1">
        <Image
          src={brand.url}
          alt={organizationName ? `Logo de ${organizationName}` : DEFAULT_LOGO_ALT}
          width={160}
          height={56}
          unoptimized
          onError={() => setFailedUrl(brand.url)}
          className="h-full w-full object-contain object-left"
        />
      </span>
    );
  }

  return <Wordmark tone="light" className="w-40" />;
}
