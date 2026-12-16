export interface Catalog {
  catalogo_id: string;
  organizacion_id: string;
  nombre: string;
  descripcion: string | null;
  campo_nombre_imagen: string | null;
  // Solo en el listado pedido con `capture`: el rol permite capturar y la tabla del catálogo es válida.
  puede_capturar?: boolean;
  // Tipo de catalogo: `normal` | `objetivos` (inmutable despues de crearlo). Metadata anterior sin valor = normal (ver lib/catalogType.ts).
  tipo_catalogo?: "normal" | "objetivos" | null;
  // Modo de vigencia: `actual` | `historico` (inmutable despues de crear el catalogo). Metadata anterior sin valor = actual (ver lib/catalogVigencia.ts).
  modo_vigencia?: "actual" | "historico" | null;
  // Normal que conserva registros dados de baja (se elige al crear): baja y reactivacion en lugar de eliminar, con filtro de estado.
  conserva_bajas?: boolean | null;
  // Historico automatico: campo de fecha inicial. Su presencia indica que el campo versionado crea vigencias al cambiar.
  campo_fecha_inicio?: string | null;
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