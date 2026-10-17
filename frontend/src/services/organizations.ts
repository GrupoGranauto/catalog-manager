import { apiGet } from "./api";
import type { OrganizationsResponse } from "@/types/organization";

export async function getOrganizations(): Promise<OrganizationsResponse> {
  return apiGet<OrganizationsResponse>("/organizations");
}