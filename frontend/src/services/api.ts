import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import {
  ACCESS_DENIED_PATH,
  isAccessNotAuthorizedResponse,
  LOGIN_DENIED_PATH,
} from "@/lib/accessGate";
import { apiErrorDigest } from "@/lib/apiErrorDigest";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export function isRedirectError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "digest" in error &&
    typeof (error as { digest?: unknown }).digest === "string" &&
    (error as { digest: string }).digest.startsWith("NEXT_REDIRECT")
  );
}

export async function apiGet<T>(endpoint: string): Promise<T> {
  const cookieStore = await cookies();
  const token = cookieStore.get("session")?.value;

  const response = await fetch(`${API_URL}${endpoint}`, {
    cache: "no-store",
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });

  if (response.status === 401) {
    redirect("/login");
  }

  // 403 ACCESS_NOT_AUTHORIZED: la cuenta no está autorizada en Catalog Manager; ninguna página carga datos y el usuario va a /login.
  if (await isAccessNotAuthorizedResponse(response)) {
    redirect(LOGIN_DENIED_PATH);
  }

  // Cualquier otro 403 (catálogo no asignado, otra organización, rol insuficiente): la sesión sigue válida y se muestra "acceso
  // denegado"; nunca se sustituye por otro catálogo. La autorización la decide el backend.
  if (response.status === 403) {
    redirect(ACCESS_DENIED_PATH);
  }

  if (!response.ok) {
    throw Object.assign(new Error(`Error API: ${response.status} ${response.statusText}`), {
      digest: apiErrorDigest(response.status, crypto.randomUUID().slice(0, 8)),
    });
  }

  return response.json();
}