"use client";

import { AlertTriangle, ShieldAlert } from "lucide-react";
import { useEffect } from "react";

import Card from "@/components/ui/Card";
import EmptyState from "@/components/ui/EmptyState";
import PageContainer from "@/components/ui/PageContainer";
import { btnPrimary } from "@/components/ui/buttons";

// Pantalla de error de toda la aplicación (antes salía la genérica de Next, en inglés).
// En producción Next oculta el mensaje real del servidor, así que el texto es genérico.
export default function AppError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  const status = error.message.match(/Error API: (\d+)/)?.[1] ?? null;
  const isForbidden = status === "403";
  const isTooManyRequests = status === "429";

  return (
    <PageContainer narrow>
      <Card padded={false}>
        <EmptyState
          icon={isForbidden ? ShieldAlert : AlertTriangle}
          title={
            isForbidden
              ? "No tienes permiso para ver esto."
              : isTooManyRequests
                ? "Demasiadas solicitudes."
                : "No se pudo cargar la página."
          }
          description={
            isForbidden
              ? "Pide a un administrador que te dé acceso."
              : isTooManyRequests
                ? "Intenta nuevamente en unos segundos."
                : "Ocurrió un error en el servidor. Intenta de nuevo."
          }
          action={
            <button type="button" onClick={reset} className={btnPrimary}>
              Reintentar
            </button>
          }
        />
      </Card>
    </PageContainer>
  );
}
