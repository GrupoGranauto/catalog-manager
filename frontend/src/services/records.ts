import { apiGet } from "./api";

// Una PÁGINA de registros (A-09): la paginación, la búsqueda y los filtros se
// ejecutan en el servidor. `total` son los registros que cumplen búsqueda y
// filtros; `total_unfiltered`, los de la tabla.
export interface RecordsResponse {
  total: number;
  total_unfiltered: number;
  limit: number;
  offset: number;
  data: Record<string, unknown>[];
}

export interface DistinctValuesResponse {
  values: { key: string; count: number }[];
  truncated: boolean;
}

export async function getRecords(
  catalogId: string,
  { limit, offset = 0 }: { limit: number; offset?: number }
): Promise<RecordsResponse> {
  return apiGet<RecordsResponse>(
    `/catalogs/${encodeURIComponent(catalogId)}/records?limit=${limit}&offset=${offset}`
  );
}

export async function getRecord(
  catalogId: string,
  registroId: string
): Promise<Record<string, unknown>> {
  return apiGet<Record<string, unknown>>(
    `/catalogs/${encodeURIComponent(catalogId)}/records/${encodeURIComponent(registroId)}`
  );
}
