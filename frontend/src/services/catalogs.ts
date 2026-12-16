import { apiGet } from "./api";
import type { TableSyncStatus } from "@/lib/tableSync";
import type { CatalogsResponse } from "@/types/catalog";

export async function getCatalogs(
  organizationId: string,
  activo: boolean = true,
  capture: boolean = false
): Promise<CatalogsResponse> {
  // `capture` pide además en qué catálogos se puede capturar ahora (`puede_capturar`); cuesta comprobar cada tabla, así que solo lo pide quien ofrece el alta.
  return apiGet<CatalogsResponse>(
    `/catalogs?organization_id=${encodeURIComponent(organizationId)}&activo=${activo}${capture ? "&capture=true" : ""}`
  );
}

export async function getTableStatus(
  catalogId: string
): Promise<TableSyncStatus> {
  return apiGet<TableSyncStatus>(
    `/catalogs/${encodeURIComponent(catalogId)}/table-status`
  );
}