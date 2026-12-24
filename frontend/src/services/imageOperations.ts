import { authFetch } from "@/lib/authFetch";
import { parseView, type DeferredView } from "@/lib/imageCreate";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export interface PendingImageOperation {
  key: string;
  state: string;
  action?: "retry" | "edit";
  code?: string;
  message?: string;
}

export async function sendImageCreate(catalogId: string, key: string, replaces: string | null, data: Record<string, unknown>, file: File): Promise<{ status: number; body: unknown }> {
  const form = new FormData();
  form.append("data", JSON.stringify(data));
  form.append("file", file);

  const headers: Record<string, string> = { "Idempotency-Key": key };

  if (replaces) {
    headers["Replaces-Key"] = replaces;
  }

  const response = await authFetch(`${API_URL}/catalogs/${catalogId}/records/with-image`, { method: "POST", headers, body: form });

  return { status: response.status, body: await response.json().catch(() => null) };
}

export async function getImageOperation(catalogId: string, key: string): Promise<DeferredView> {
  const response = await authFetch(`${API_URL}/catalogs/${catalogId}/image-operations/${encodeURIComponent(key)}`);

  if (!response.ok) {
    throw new Error(String(response.status));
  }

  return parseView(await response.json().catch(() => null));
}

export async function resumeImageOperation(catalogId: string, key: string): Promise<number> {
  return (await authFetch(`${API_URL}/catalogs/${catalogId}/image-operations/${encodeURIComponent(key)}/resume`, { method: "POST" })).status;
}

export async function listImageOperations(catalogId: string): Promise<PendingImageOperation[]> {
  const response = await authFetch(`${API_URL}/catalogs/${catalogId}/image-operations`);

  if (!response.ok) {
    return [];
  }

  const body = await response.json().catch(() => null);

  return Array.isArray(body?.operations) ? body.operations : [];
}

export async function recoverImageOperation(catalogId: string, key: string): Promise<{ values: Record<string, unknown>; photo: { filename: string; extension: string }; file: Blob } | null> {
  const base = `${API_URL}/catalogs/${catalogId}/image-operations/${encodeURIComponent(key)}`;
  const data = await authFetch(`${base}/recover`);

  if (!data.ok) {
    return null;
  }

  const photo = await authFetch(`${base}/photo`);

  if (!photo.ok) {
    return null;
  }

  const body = await data.json();

  return { values: body.values ?? {}, photo: body.photo, file: await photo.blob() };
}
