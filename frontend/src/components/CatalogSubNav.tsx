"use client";

import { Columns3, Table2, Upload } from "lucide-react";

import { useRole } from "@/components/Can";
import SubNav, { type SubNavItem } from "@/components/ui/SubNav";
import { canImportRecords, canViewFieldConfiguration } from "@/lib/uiPermissions";

export type CatalogView = "records" | "fields" | "import";

// Navegación contextual del catálogo: Registros, Campos e Importar. Mismas reglas de visibilidad que el menú lateral (Campos e Importar no se dibujan para quien no puede usarlos; el
// backend sigue siendo la autoridad de cada petición).
export default function CatalogSubNav({
  organizationId,
  catalogId,
  current,
}: {
  organizationId: string;
  catalogId: string;
  current: CatalogView;
}) {
  const role = useRole(organizationId);
  const base = `/organizations/${organizationId}/catalogs/${catalogId}`;

  const items: SubNavItem[] = [
    { label: "Registros", href: base, icon: Table2, current: current === "records" },
  ];

  if (canViewFieldConfiguration(role)) {
    items.push({ label: "Campos", href: `${base}/fields`, icon: Columns3, current: current === "fields" });
  }

  if (canImportRecords(role)) {
    items.push({ label: "Importar", href: `${base}/import`, icon: Upload, current: current === "import" });
  }

  return <SubNav label="Secciones del catálogo" items={items} />;
}
