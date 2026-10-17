import { apiGet } from "./api";

export interface AuditEvent {
  auditoria_id: string;
  usuario_id: string;
  usuario_email: string | null;
  organizacion_id: string;
  catalogo_id: string | null;
  catalogo_nombre: string | null;
  registro_id: string | null;
  accion: string;
  campo: string | null;
  valor_anterior: string | null;
  valor_nuevo: string | null;
  fecha_evento: string;
}

export interface AuditResponse {
  total: number;
  data: AuditEvent[];
}

export async function getOrganizationAudit(
  organizationId: string
): Promise<AuditResponse> {
  return apiGet<AuditResponse>(
    `/users/organizations/${encodeURIComponent(organizationId)}/audit`
  );
}
