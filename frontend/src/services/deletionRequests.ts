import { apiGet } from "./api";

export interface DeletionRequest {
  catalogo_id: string;
  organizacion_id: string;
  nombre: string;
  descripcion: string | null;
  tabla_bigquery: string;
  borrado_solicitado_por: string | null;
  fecha_actualizacion: string | null;
  organizacion_nombre: string | null;
  organizacion_codigo: string | null;
}

export interface DeletionRequestsResponse {
  total: number;
  data: DeletionRequest[];
}

// Solo SUPER_ADMIN: solicitudes de borrado definitivo de todas las organizaciones.
export async function getDeletionRequests(): Promise<DeletionRequestsResponse> {
  return apiGet<DeletionRequestsResponse>("/admin/deletion-requests");
}

export interface UserDeletionRequest {
  usuario_id: string;
  email: string;
  nombre: string;
  solicitado_en: string | null;
  solicitado_por: string | null;
}

// Solo SUPER_ADMIN: usuarios desactivados cuya eliminacion definitiva espera aprobacion.
export async function getUserDeletionRequests(): Promise<{ total: number; data: UserDeletionRequest[] }> {
  return apiGet("/admin/user-deletion-requests");
}
