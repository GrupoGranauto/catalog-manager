import type { ReactNode } from "react";

// Contenedor de contenido para las páginas ya migradas al nuevo diseño. El landmark <main id="main-content"> lo pone el App Shell (uno solo por página); aquí es un <div>. Relleno superior compacto: ruta y título viven en la barra superior (encabezado compacto global).
export default function PageContainer({
  children,
  className = "",
  narrow = false,
  medium = false,
}: {
  children: ReactNode;
  className?: string;
  narrow?: boolean;
  medium?: boolean;
}) {
  return (
    <div
      className={`mx-auto w-full space-y-6 px-4 py-4 sm:px-6 sm:py-5 lg:px-8 ${
        narrow ? "max-w-3xl" : medium ? "max-w-5xl" : "max-w-360"
      } ${className}`}
    >
      {children}
    </div>
  );
}
