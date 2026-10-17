export interface Organization {
  organizacion_id: string;
  nombre: string;
  codigo: string;
  proyecto_bigquery: string;
  dataset_catalogos: string;
  activo: boolean;
  ruta_ftp_base: string | null;
  url_publica_base: string | null;
}

export interface OrganizationsResponse {
  total: number;
  data: Organization[];
}