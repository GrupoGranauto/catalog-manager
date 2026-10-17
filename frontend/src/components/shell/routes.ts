// Lectura (solo de presentación) de la URL actual para el sidebar y las migas
// de pan. No define rutas nuevas: solo interpreta las que ya existen.

export interface ShellPath {
  orgId: string | null;
  catalogId: string | null;
  // Segmentos después de /organizations/[orgId]
  afterOrg: string[];
  // Segmentos después de /catalogs/[catalogId]
  afterCatalog: string[];
}

const NON_CATALOG_SEGMENTS = ["new", "inactive"];

export function parseShellPath(pathname: string): ShellPath {
  const segments = pathname.split("/").filter(Boolean);

  const orgId =
    segments[0] === "organizations" && segments[1] && segments[1] !== "new"
      ? segments[1]
      : null;

  const afterOrg = orgId ? segments.slice(2) : [];

  const catalogId =
    afterOrg[0] === "catalogs" &&
    afterOrg[1] &&
    !NON_CATALOG_SEGMENTS.includes(afterOrg[1])
      ? afterOrg[1]
      : null;

  const afterCatalog = catalogId ? afterOrg.slice(2) : [];

  return { orgId, catalogId, afterOrg, afterCatalog };
}
