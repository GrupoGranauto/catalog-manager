import Link from "next/link";

import { tabClass, tabsRowClass, tabsScrollClass } from "@/components/ui/tabs";

export interface SubNavItem {
  label: string;
  href: string;
  current?: boolean;
}

// Navegación contextual de una sección (por ejemplo, las vistas de un catálogo): enlaces reales (cada uno es una ruta), el actual marcado con aria-current. Usa el estilo único de pestañas
// (`ui/tabs`); en pantallas angostas se desplaza horizontalmente sin partir las etiquetas.
export default function SubNav({ label, items }: { label: string; items: SubNavItem[] }) {
  return (
    <nav aria-label={label} className={tabsScrollClass}>
      <ul className={tabsRowClass}>
        {items.map(({ label: itemLabel, href, current }) => (
          <li key={href} className="flex">
            <Link href={href} aria-current={current ? "page" : undefined} className={tabClass(current === true)}>
              {itemLabel}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
