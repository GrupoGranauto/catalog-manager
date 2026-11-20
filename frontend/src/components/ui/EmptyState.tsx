import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

interface EmptyStateProps {
  icon: LucideIcon;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  // Etiqueta del titulo. Por omision un párrafo (estados vacios dentro de una pagina); una pantalla que ocupa toda la pagina usa un encabezado.
  titleAs?: "p" | "h1" | "h2";
}

export default function EmptyState({
  icon: Icon,
  title,
  description,
  action,
  titleAs: Title = "p",
}: EmptyStateProps) {
  return (
    <div className="flex flex-col items-center px-6 py-12 text-center">
      <span className="flex h-16 w-16 items-center justify-center rounded-full bg-primary-soft text-primary">
        <Icon className="h-8 w-8" strokeWidth={1.75} aria-hidden="true" />
      </span>

      <Title className="mt-4 text-lg font-semibold text-ink">{title}</Title>

      {description && (
        <p className="mt-1 max-w-md text-sm text-secondary">{description}</p>
      )}

      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}
