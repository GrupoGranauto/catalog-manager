import type { ReactNode } from "react";

// Contenedor de contenido para las páginas ya migradas al nuevo diseño. El landmark <main id="main-content"> lo pone el App Shell (uno solo por página); aquí es un <div>.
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
      className={`mx-auto w-full space-y-6 px-4 py-6 sm:px-6 sm:py-8 lg:px-8 ${
        narrow ? "max-w-3xl" : medium ? "max-w-5xl" : "max-w-360"
      } ${className}`}
    >
      {children}
    </div>
  );
}
