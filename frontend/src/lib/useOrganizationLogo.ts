"use client";

import { useEffect, useState } from "react";

import { authFetch } from "@/lib/authFetch";
import {
  LOGO_CHANGED_EVENT,
  bindLogoObjectUrl,
  loadOrganizationLogo,
  resolveBrandLogo,
  shouldRequestLogo,
  type BoundLogo,
  type BrandLogo,
} from "@/lib/organizationLogo";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Logo que corresponde a la organizacion actual (null = no hay organizacion -> logo general). Cualquier fallo (sin logo, sin acceso, FTPS caido) devuelve el logo general:
// el branding nunca impide usar la plataforma. La URL de objeto se revoca al cambiar de organizacion o desmontar.
export function useOrganizationLogo(organizationId: string | null, hasLogo?: boolean | null): BrandLogo {
  const [logo, setLogo] = useState<{ organizationId: string; url: string } | null>(null);
  const [refresh, setRefresh] = useState(0);

  // El logo de esta organizacion cambio (alta, reemplazo o baja): se vuelve a pedir.
  useEffect(() => {
    function handleChanged(event: Event) {
      const changed = (event as CustomEvent<{ organizationId?: string }>).detail?.organizationId;

      if (changed === organizationId) {
        setRefresh((value) => value + 1);
      }
    }

    window.addEventListener(LOGO_CHANGED_EVENT, handleChanged);

    return () => window.removeEventListener(LOGO_CHANGED_EVENT, handleChanged);
  }, [organizationId]);

  // Se calcula en cada render: tras un alta o baja el evento de arriba vuelve a dibujar y la respuesta cambia.
  const request = organizationId !== null && shouldRequestLogo(organizationId, hasLogo);

  useEffect(() => {
    if (!organizationId || !request) {
      return;
    }

    let cancelled = false;
    let bound: BoundLogo | null = null;

    loadOrganizationLogo(API_URL, organizationId, authFetch).then((blob) => {
      if (cancelled) {
        return;
      }

      bound = blob ? bindLogoObjectUrl(blob) : null;
      setLogo(bound ? { organizationId, url: bound.url } : null);
    });

    return () => {
      cancelled = true;
      bound?.release();
      setLogo(null);
    };
  }, [organizationId, refresh, request]);

  return resolveBrandLogo(organizationId, logo);
}
