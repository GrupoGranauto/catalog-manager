import { apiGet } from "./api";
import type { TableSyncStatus } from "@/lib/tableSync";
import type { CatalogsResponse } from "@/types/catalog";

export async function getCatalogs(
  organizationId: string,
  activo: boolean = true
): Promise<CatalogsResponse> {
  return apiGet<CatalogsResponse>(
    `/catalogs?organization_id=${encodeURIComponent(organizationId)}&activo=${activo}`
  );
}

export async function getTableStatus(
  catalogId: string
): Promise<TableSyncStatus> {
  return apiGet<TableSyncStatus>(
    `/catalogs/${encodeURIComponent(catalogId)}/table-status`
  );
}