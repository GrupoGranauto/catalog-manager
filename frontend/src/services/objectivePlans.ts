import { apiGet } from "./api";

export interface ObjectivePlanSummary {
  plan_id: string;
  nombre: string;
}

// Planes visibles para quien consulta: el backend ya filtra (quien configura o aprueba ve todos; los demás, donde tienen permiso).
export async function getObjectivePlans(organizationId: string): Promise<ObjectivePlanSummary[]> {
  return apiGet<ObjectivePlanSummary[]>(`/objective-plans?organizacion_id=${encodeURIComponent(organizationId)}`);
}
