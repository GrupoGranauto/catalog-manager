"use client";

import type { ReactNode } from "react";

import { useAuth } from "@/context/AuthContext";

export default function SuperAdminOnly({
  children,
}: {
  children: ReactNode;
}) {
  const { appUser } = useAuth();

  if (!appUser?.is_super_admin) {
    return null;
  }

  return <>{children}</>;
}
