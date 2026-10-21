"use client";

import "./globals.css";

// Último recurso: error en el propio layout raíz (reemplaza al layout, por eso lleva <html>).
export default function GlobalError({ reset }: { reset: () => void }) {
  return (
    <html lang="es">
      <body className="flex min-h-screen items-center justify-center bg-gray-50 p-6">
        <div className="text-center">
          <h1 className="text-xl font-semibold">No se pudo cargar la aplicación.</h1>
          <p className="mt-2 text-sm text-gray-600">
            Ocurrió un error inesperado. Intenta de nuevo.
          </p>
          <button
            type="button"
            onClick={reset}
            className="mt-4 rounded-md bg-gray-900 px-4 py-2 text-sm font-medium text-white"
          >
            Reintentar
          </button>
        </div>
      </body>
    </html>
  );
}
