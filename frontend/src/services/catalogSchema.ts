import { apiGet } from "./api";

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
  catalog: {
    catalogo_id: string;
    organizacion_id: string;
    nombre: string;
    descripcion: string | null;
    permite_imagenes: boolean;
    campo_nombre_imagen: string | null;
  };

  fields: CatalogField[];
}

export async function getCatalogSchema(
  catalogId: string
): Promise<CatalogSchemaResponse> {
  return apiGet<CatalogSchemaResponse>(
    `/catalogs/${encodeURIComponent(catalogId)}/schema`
  );
}