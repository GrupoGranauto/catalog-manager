import { apiGet } from "./api";
import type { Catalog } from "@/types/catalog";

export interface CatalogField {
  campo_id: string;
  catalogo_id: string;
  nombre_campo: string;
  etiqueta: string;
  tipo: string;
  obligatorio: boolean;
  orden: number;
  activo: boolean;
}

export interface CatalogSchemaResponse {
  // El backend devuelve el catálogo completo (incluida tabla_bigquery). Los
  // campos de borrado y fechas son opcionales en el tipo y aquí no vienen.
  catalog: Catalog;

  fields: CatalogField[];
}

export async function getCatalogSchema(
  catalogId: string
): Promise<CatalogSchemaResponse> {
  return apiGet<CatalogSchemaResponse>(
    `/catalogs/${encodeURIComponent(catalogId)}/schema`
  );
}