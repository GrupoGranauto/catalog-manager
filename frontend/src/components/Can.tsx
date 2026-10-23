"use client";

import type { ReactNode } from "react";

import { useAuth } from "@/context/AuthContext";
import { can, effectiveRole, type Role, type UiCapability } from "@/lib/uiPermissions";

// Rol efectivo del usuario en una organizacion (de la sesion que devolvio el backend).
export function useRole(organizationId: string | null | undefined): Role | null {
  const { appUser } = useAuth();

  return effectiveRole(appUser, organizationId);
}

// Dibuja `children` solo si el rol efectivo tiene esa capacidad. Si no, NO se renderiza nada (ni deshabilitado ni vacio). El backend sigue siendo la autoridad.
export default function Can({
  organizationId,
  capability,
  children,
}: {
  organizationId: string;
  capability: UiCapability;
  children: ReactNode;
}) {
  const role = useRole(organizationId);

  return can(role, capability) ? <>{children}</> : null;
}
