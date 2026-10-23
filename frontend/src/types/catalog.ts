export interface Catalog {
  catalogo_id: string;
  organizacion_id: string;
  nombre: string;
  descripcion: string | null;
  campo_nombre_imagen: string | null;
  // Metadata de infraestructura: solo SUPER_ADMIN y el ADMIN de la organización (ausente para VIEWER y EDITOR).
  permite_imagenes?: boolean;
  proyecto_bigquery?: string;
  dataset_bigquery?: string;
  tabla_bigquery?: string;
  ruta_imagenes?: string | null;
  url_publica_imagenes?: string | null;
  activo: boolean;
  borrado_solicitado?: boolean | null;
  borrado_solicitado_por?: string | null;
  fecha_creacion?: string | null;
  fecha_actualizacion?: string | null;
}

export interface CatalogsResponse {
  total: number;
  data: Catalog[];
}