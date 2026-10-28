import type { ReactNode } from "react";

interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  leading?: ReactNode;
}

// Cabecera estándar de página. Las migas de pan viven en la Topbar del shell.
export default function PageHeader({
  title,
  description,
  actions,
  leading,
}: PageHeaderProps) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="flex min-w-0 items-center gap-4">
        {leading}

        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight text-ink sm:text-ai-h1">
            {title}
          </h1>

          {description && (
            <p className="mt-1 text-base text-secondary">{description}</p>
          )}
        </div>
      </div>

      {actions && (
        <div className="flex flex-wrap items-center gap-2">{actions}</div>
      )}
    </div>
  );
}
