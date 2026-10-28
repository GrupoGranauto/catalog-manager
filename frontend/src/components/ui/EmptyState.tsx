import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

interface EmptyStateProps {
  icon: LucideIcon;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
}

export default function EmptyState({
  icon: Icon,
  title,
  description,
  action,
}: EmptyStateProps) {
  return (
    <div className="flex flex-col items-center px-6 py-12 text-center">
      <span className="flex h-16 w-16 items-center justify-center rounded-full bg-primary-soft text-primary">
        <Icon className="h-8 w-8" strokeWidth={1.75} aria-hidden="true" />
      </span>

      <p className="mt-4 text-lg font-semibold text-ink">{title}</p>

      {description && (
        <p className="mt-1 max-w-md text-sm text-secondary">{description}</p>
      )}

      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}
