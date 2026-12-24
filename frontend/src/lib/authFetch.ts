"use client";

import { signOut } from "firebase/auth";
import { signOutSafely } from "@/lib/signOut";

import { ACCESS_DENIED_EVENT, isAccessNotAuthorizedResponse } from "@/lib/accessGate";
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
    const response = await fetch(input, { ...init, headers });

    // 401 = el backend ya no acepta este token (vencido, revocado, cuenta deshabilitada). Se cierra la sesión local
    // una sola vez; RequireAuth redirige a /login. Un 403 de recurso (sin permiso) no cierra sesión; solo el 403 de
    // acceso a la plataforma (ACCESS_NOT_AUTHORIZED, p. ej. se revocó el último acceso) saca al usuario.
    if (response.status === 401 && token && auth.currentUser) {
      void signOutSafely(() => signOut(auth));
    } else if (token && (await isAccessNotAuthorizedResponse(response))) {
      window.dispatchEvent(new Event(ACCESS_DENIED_EVENT));
    }

    return response;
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
