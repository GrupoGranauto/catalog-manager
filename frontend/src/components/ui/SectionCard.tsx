import type { ReactNode } from "react";

import Card from "@/components/ui/Card";

interface SectionCardProps {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  // Sin padding interno: para tablas que ocupan todo el ancho de la tarjeta.
  flush?: boolean;
}

export default function SectionCard({
  title,
  description,
  actions,
  children,
  className = "",
  flush = false,
}: SectionCardProps) {
  return (
    <Card padded={false} className={className}>
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-6 py-4">
        <div>
          <h2 className="text-lg font-semibold text-ink">{title}</h2>

          {description && (
            <p className="mt-1 text-sm text-secondary">{description}</p>
          )}
        </div>

        {actions}
      </div>

      <div className={flush ? "" : "p-6"}>{children}</div>
    </Card>
  );
}
