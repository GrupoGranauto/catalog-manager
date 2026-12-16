import { apiGet } from "./api";
import type { DashboardOverview, FavoritesResponse, GeneralOverview } from "@/types/dashboard";

export async function getDashboard(organizationId: string): Promise<DashboardOverview> {
  return apiGet<DashboardOverview>(`/organizations/${encodeURIComponent(organizationId)}/dashboard`);
}

export async function getGeneralOverview(): Promise<GeneralOverview> {
  return apiGet<GeneralOverview>("/dashboard/overview");
}

export async function getFavorites(organizationId: string): Promise<FavoritesResponse> {
  return apiGet<FavoritesResponse>(`/organizations/${encodeURIComponent(organizationId)}/favorites`);
}
