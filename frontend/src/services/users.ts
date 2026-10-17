import { apiGet } from "./api";

export interface OrganizationRole {
  usuario_organizacion_id: string;
  usuario_id: string;
  organizacion_id: string;
  rol: string;
  email: string;
  nombre: string;
}

export interface OrganizationRolesResponse {
  total: number;
  data: OrganizationRole[];
}

export async function getOrganizationRoles(
  organizationId: string
): Promise<OrganizationRolesResponse> {
  return apiGet<OrganizationRolesResponse>(
    `/users/organizations/${encodeURIComponent(organizationId)}/roles`
  );
}
