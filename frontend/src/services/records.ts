import { apiGet } from "./api";

export interface RecordsResponse {
  total: number;
  data: Record<string, unknown>[];
}

export async function getRecords(
  catalogId: string
): Promise<RecordsResponse> {
  return apiGet<RecordsResponse>(
    `/catalogs/${encodeURIComponent(catalogId)}/records`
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