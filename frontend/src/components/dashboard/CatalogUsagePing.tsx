"use client";

import { useEffect } from "react";

import { authFetch } from "@/lib/authFetch";
import { usagePath } from "@/lib/favorites";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Cuenta la apertura del catalogo (base de los frecuentes). No dibuja nada y un fallo nunca se muestra: el uso es una ayuda, no una operacion.
export default function CatalogUsagePing({ organizationId, catalogId }: { organizationId: string; catalogId: string }) {
  useEffect(() => {
    authFetch(`${API_URL}${usagePath(organizationId, catalogId)}`, { method: "POST" }).catch(() => undefined);
  }, [organizationId, catalogId]);

  return null;
}
