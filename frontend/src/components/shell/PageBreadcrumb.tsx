"use client";

import { usePathname } from "next/navigation";

import { useShell } from "@/components/shell/ShellContext";
import Breadcrumb from "@/components/ui/Breadcrumb";
import { buildBreadcrumbs } from "@/lib/breadcrumbs";

// Une la ruta actual y las etiquetas que el shell ya conoce con el componente visual de migas. Lo dibuja el PageHeader (las migas ya no viven en el Header global).
export default function PageBreadcrumb() {
  const pathname = usePathname() ?? "";
  const { organizationNames, labels } = useShell();

  return <Breadcrumb items={buildBreadcrumbs(pathname, { organizationNames, labels })} />;
}
