"use client";

import { AlertTriangle, SearchX, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useEffect } from "react";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import { btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { apiErrorStatus } from "@/lib/apiErrorDigest";

export default function OrganizationSectionError({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  const status = apiErrorStatus(error);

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
              <button type="button" onClick={retry} className={btnPrimary}>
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
