import { apiGet } from "./api";
import type { CalculatedFormula } from "@/lib/calculatedFields";
import type { ReferenceContract } from "@/lib/referenceFields";
import type { Catalog } from "@/types/catalog";

export interface CatalogField {
  campo_id: string;
  catalogo_id: string;
  nombre_campo: string;
  etiqueta: string;
  // Descripcion funcional (la ven todos los roles) y funcion convencional del campo: VIEWER y EDITOR reciben un alias en `nombre_campo`, no el nombre fisico de la columna.
  descripcion?: string | null;
  funcion?: "estatus" | "fecha_baja" | "foto" | null;
  tipo: string;
  obligatorio: boolean;
  orden: number;
  activo: boolean;
  // Campo calculado (solo lectura, se calcula en la vista de BigQuery). VIEWER y EDITOR reciben `calculado` pero NO `calculo`; ADMIN y SUPER_ADMIN reciben ambos.
  // Con la funcion apagada en el backend las dos claves no existen.
  calculado?: boolean;
  calculo?: CalculatedFormula | null;
  // Configuracion de vigencia (catalogo historico): campos de la clave de negocio y campos que generan una nueva vigencia. Solo la reciben quienes pueden escribir registros.
  clave_negocio?: boolean | null;
  versionado?: boolean | null;
  // CAT-LOOKUP: campo REFERENCIA (lo reciben todos los roles; con la funcion apagada la clave no existe). El contrato (ids del origen) y la marca de llave solo llegan a ADMIN y SUPER_ADMIN:
  // `clave_referencia` true = llave declarada del catalogo; false = reservada (se declaro antes y se retiro).
  es_referencia?: boolean;
  referencia?: ReferenceContract | null;
  clave_referencia?: boolean | null;
}

export interface CatalogSchemaResponse {
  // El backend devuelve el catálogo con sus campos funcionales; la metadata de infraestructura (p. ej. tabla_bigquery) solo llega a SUPER_ADMIN
  // y al ADMIN de la organización. Los campos de borrado y fechas son opcionales en el tipo.
  catalog: Catalog;

  fields: CatalogField[];

  // Solo llega con la funcion encendida en el backend y para el alta normal; sin ella no se envia Idempotency-Key.
  capabilities?: { idempotent_create?: boolean; reference_keys?: boolean; image_create?: boolean; image_create_deferred?: boolean };
}

export async function getCatalogSchema(
  catalogId: string
): Promise<CatalogSchemaResponse> {
  return apiGet<CatalogSchemaResponse>(
    `/catalogs/${encodeURIComponent(catalogId)}/schema`
  );
}