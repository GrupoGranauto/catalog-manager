import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

export interface PageMetaItem {
  icon: LucideIcon;
  // Nombre del dato (para lectores de pantalla): «Tabla», «Registros»...
  label: string;
  value: ReactNode;
}

// Datos de contexto de una página en una sola línea (icono + dato). Los iconos son decorativos: la etiqueta se anuncia como texto oculto.
export default function PageMeta({ items }: { items: PageMetaItem[] }) {
  const visible = items.filter((item) => item.value !== null && item.value !== undefined && item.value !== "");

  if (visible.length === 0) {
    return null;
  }

  return (
    <dl className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-sm text-muted">
      {visible.map(({ icon: Icon, label, value }) => (
        <div key={label} className="inline-flex min-w-0 items-center gap-1.5">
          <dt className="sr-only">{label}</dt>

          <Icon className="h-4 w-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />

          <dd className="min-w-0 break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
