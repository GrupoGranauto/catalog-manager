"use client";

import { AlertTriangle, SearchX, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useEffect } from "react";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";

export default function OrganizationSectionError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  const statusMatch = error.message.match(/Error API: (\d+)/);
  const status = statusMatch ? statusMatch[1] : null;

  const isForbidden = status === "403";
  const isNotFound = status === "404";
  // A-15: el backend limita la frecuencia de las peticiones; no es un error de la aplicación.
  const isTooManyRequests = status === "429";

  return (
    <PageContainer narrow>
      <Card padded={false}>
        <EmptyState
          icon={isForbidden ? ShieldAlert : isNotFound ? SearchX : AlertTriangle}
          title={
            isForbidden
              ? "No tienes permiso para ver esto."
              : isNotFound
                ? "No se encontró lo que buscabas."
                : isTooManyRequests
                  ? "Demasiadas solicitudes."
                  : "Ocurrió un error inesperado."
          }
          description={
            isForbidden
              ? "Pide a un administrador que te asigne un rol en esta organización."
              : isTooManyRequests
                ? "Intenta nuevamente en unos segundos."
                : undefined
          }
          action={
            <div className="flex flex-wrap justify-center gap-3">
              <button type="button" onClick={reset} className={btnPrimary}>
                Reintentar
              </button>

              <Link href="/" className={btnSecondary}>
                Volver a organizaciones
              </Link>
            </div>
          }
        />
      </Card>
    </PageContainer>
  );
}
