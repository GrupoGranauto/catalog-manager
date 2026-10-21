"use client";

import { auth } from "@/lib/firebase";

export async function authFetch(
  input: string,
  init: RequestInit = {}
): Promise<Response> {
  const token = await auth.currentUser?.getIdToken();

  const headers = new Headers(init.headers);

  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  try {
    return await fetch(input, { ...init, headers });
  } catch (error) {
    // Un fallo de red (servidor apagado, sin conexión, CORS) lo reporta el navegador en su propio
    // idioma ("Failed to fetch"); se cambia por un mensaje claro en español. Una cancelación
    // voluntaria (AbortController) se deja pasar tal cual.
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }

    throw new Error(
      "No se pudo conectar con el servidor. Revisa tu conexión e intenta de nuevo."
    );
  }
}
