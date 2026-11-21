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
    <div className="flex flex-col items-center px-6 py-10 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-lg border border-primary-soft-border bg-primary-soft text-primary">
        <Icon className="h-6 w-6" strokeWidth={1.75} aria-hidden="true" />
      </span>

      <Title className="mt-4 text-base font-semibold text-ink">{title}</Title>

      {description && (
        <p className="mt-1 max-w-md text-sm text-secondary">{description}</p>
      )}

      {action && <div className="mt-5 flex flex-wrap items-center justify-center gap-2">{action}</div>}
    </div>
  );
}
