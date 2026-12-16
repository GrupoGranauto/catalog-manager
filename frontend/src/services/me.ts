"use client";

import type { MyProfile } from "@/lib/profile";
import { authFetch } from "@/lib/authFetch";

// Cliente de /me: datos propios del usuario autenticado. Ninguna operacion recibe el id de otra persona.

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function request<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<T> {
  const response = await authFetch(`${API_URL}/me${path}`, { ...init, headers: init?.body ? { "Content-Type": "application/json" } : undefined });

  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;

    throw new Error(typeof body?.detail === "string" ? body.detail : fallback);
  }

  return (await response.json()) as T;
}

export const getMyProfile = () => request<MyProfile>("/profile", undefined, "No se pudo cargar tu perfil.");

export const updateMyProfile = (input: { nombre?: string; telefono?: string }) =>
  request<MyProfile>("/profile", { method: "PUT", body: JSON.stringify(input) }, "No se pudo guardar tu perfil.");

// La fotografia se pide con el token (no es publica): devuelve la imagen o null si no hay.
export async function getMyPhoto(): Promise<Blob | null> {
  const response = await authFetch(`${API_URL}/me/photo`);

  return response.ok ? response.blob() : null;
}

export const saveMyPhoto = (foto: string) => request<MyProfile>("/photo", { method: "PUT", body: JSON.stringify({ foto }) }, "No se pudo guardar la fotografía.");

export const removeMyPhoto = () => request<MyProfile>("/photo", { method: "DELETE" }, "No se pudo quitar la fotografía.");

export const restoreMyPhoto = () => request<MyProfile>("/photo/restore", { method: "POST" }, "No se pudo restaurar la fotografía.");

export const requestEmailChange = (email: string) =>
  request<{ email: string }>("/email-change", { method: "POST", body: JSON.stringify({ email }) }, "No se pudo solicitar el cambio de correo.");

export const putLastOrganization = (organizacionId: string) =>
  request<{ available: boolean }>("/last-organization", { method: "PUT", body: JSON.stringify({ organizacion_id: organizacionId }) }, "No se pudo recordar la organización.");
