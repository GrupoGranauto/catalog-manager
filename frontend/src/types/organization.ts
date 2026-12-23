export interface Organization {
  organizacion_id: string;
  nombre: string;
  // Colores del icono (identidad visual: los recibe cualquier usuario que ve la organización). El backend siempre los envía válidos; si faltan, se usan los predeterminados.
  color_icono_fondo?: string | null;
  color_icono_texto?: string | null;
  // ¿Tiene logo propio? Ausente si la API es anterior: en ese caso el logo se pide como siempre.
  tiene_logo?: boolean;
  // Metadata administrativa: el backend la envia SOLO a SUPER_ADMIN y al ADMIN de la organizacion (ausente, no null, para VIEWER y EDITOR).
  codigo?: string;
  activo?: boolean;
  // Metadata de infraestructura: el backend la envía SOLO a SUPER_ADMIN y al ADMIN de la organización. Para VIEWER y EDITOR estos campos están
  // AUSENTES (no son null): la interfaz dibuja lo que llegó, nunca decide por rol.
  proyecto_bigquery?: string;
  dataset_catalogos?: string;
  ruta_ftp_base?: string | null;
  url_publica_base?: string | null;
}

export interface OrganizationsResponse {
  total: number;
  data: Organization[];
}