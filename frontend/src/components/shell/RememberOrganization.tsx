"use client";

import { usePathname } from "next/navigation";
import { useEffect } from "react";

import { parseShellPath } from "@/components/shell/routes";
import { rememberOrganization, useMyProfile } from "@/lib/useMyProfile";

// Recuerda la ultima organizacion visitada (para mostrarla primero en el selector; nunca entra sola). No dibuja nada.
export default function RememberOrganization() {
  const { orgId } = parseShellPath(usePathname());
  const profile = useMyProfile();
  const ready = profile !== null;

  useEffect(() => {
    if (orgId && ready) {
      rememberOrganization(orgId);
    }
  }, [orgId, ready]);

  return null;
}
