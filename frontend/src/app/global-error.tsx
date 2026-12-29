"use client";

import { btnPrimary } from "@/components/ui/buttons";

import "./globals.css";

// Último recurso: error en el propio layout raíz (reemplaza al layout, por eso lleva <html>).
export default function GlobalError({ retry }: { retry: () => void }) {
  return (
    <html lang="es">
      <body className="flex min-h-screen items-center justify-center bg-background p-6">
        <div className="text-center">
          <h1 className="text-xl font-semibold">No se pudo cargar la aplicación.</h1>
          <p className="mt-2 text-sm text-muted">
            Ocurrió un error inesperado. Intenta de nuevo.
          </p>
          <button
            type="button"
            onClick={retry}
            className={`${btnPrimary} mt-4`}
          >
            Reintentar
          </button>
        </div>
      </body>
    </html>
  );
}
