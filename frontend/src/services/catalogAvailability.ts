import { ACCESS_DENIED_PATH } from "@/lib/accessGate";
import { resolveCatalogSchema, type CatalogSchemaLookup } from "@/lib/catalogAvailability";

import { getCatalogSchema, type CatalogSchemaResponse } from "./catalogSchema";
import { getCatalogs } from "./catalogs";

// Esquema del catalogo de una URL directa. Catalogo activo: exactamente la misma lectura de siempre (sin lecturas extra). 404: ver lib/catalogAvailability.ts.
export function lookupCatalogSchema(
  organizationId: string,
  catalogId: string
): Promise<CatalogSchemaLookup<CatalogSchemaResponse>> {
  return resolveCatalogSchema(
    {
      getSchema: getCatalogSchema,
      getInactiveCatalogs: (organization) => getCatalogs(organization, false),
      accessDeniedPath: ACCESS_DENIED_PATH,
    },
    organizationId,
    catalogId
  );
}
