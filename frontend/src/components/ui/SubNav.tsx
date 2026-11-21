import type { LucideIcon } from "lucide-react";
import Link from "next/link";

export interface SubNavItem {
  label: string;
  href: string;
  icon?: LucideIcon;
  current?: boolean;
}

// Navegación contextual de una sección (por ejemplo, las vistas de un catálogo): enlaces reales (cada uno es una ruta), el actual marcado con aria-current. En pantallas angostas
// se desplaza horizontalmente sin partir las etiquetas.
export default function SubNav({ label, items }: { label: string; items: SubNavItem[] }) {
  return (
    <nav aria-label={label} className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
      <ul className="flex min-w-max gap-1 border-b border-line">
        {items.map(({ label: itemLabel, href, icon: Icon, current }) => (
          <li key={href}>
            <Link
              href={href}
              aria-current={current ? "page" : undefined}
              className={`-mb-px inline-flex items-center gap-2 whitespace-nowrap border-b-2 px-3 py-2.5 text-sm font-medium transition-colors duration-100 ${
                current
                  ? "border-primary text-primary"
                  : "border-transparent text-muted hover:border-line-strong hover:text-ink"
              }`}
            >
              {Icon && <Icon className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />}
              {itemLabel}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
