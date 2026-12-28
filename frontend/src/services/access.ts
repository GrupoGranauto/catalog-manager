"use client";

import {
  DETAIL_PAGE_SIZE,
  MAX_DETAIL_PAGES,
  buildUsersQuery,
  parseApiError,
  type AccessOptions,
  type AccessUser,
  type AccessUsersResponse,
  type UsersQuery,
} from "@/lib/accessAdmin";
import { authFetch } from "@/lib/authFetch";

// Cliente de /access. Todas las operaciones pasan por authFetch (token de Firebase); un 403 de acceso a la plataforma saca al usuario (authFetch),
// y cualquier otro error llega como AccessApiError con el codigo y el mensaje del backend.

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export class AccessApiError extends Error {
  status: number;
  code: string | null;
  requiresConfirmation: boolean;

  constructor(status: number, code: string | null, message: string, requiresConfirmation: boolean) {
    super(message);
    this.name = "AccessApiError";
    this.status = status;
    this.code = code;
    this.requiresConfirmation = requiresConfirmation;
  }
}

async function request<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<T> {
  const response = await authFetch(`${API_URL}/access${path}`, {
    ...init,
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
  });

  if (!response.ok) {
    let body: unknown = null;

    try {
      body = await response.json();
    } catch {
      body = null;
    }

    const info = parseApiError(response.status, body, fallback);

    throw new AccessApiError(response.status, info.code, info.message, info.requiresConfirmation);
  }

  return (await response.json()) as T;
}

const json = (method: string, body: unknown): RequestInit => ({ method, body: JSON.stringify(body) });

export const getAccessOptions = () => request<AccessOptions>("/options", undefined, "No se pudieron cargar las opciones.");

export const getAccessUsers = (query: UsersQuery, signal?: AbortSignal) =>
  request<AccessUsersResponse>(`/users?${buildUsersQuery(query)}`, { signal }, "No se pudo cargar la lista de usuarios.");

// Un usuario por id, sin endpoint nuevo: se recorre /access/users hasta encontrarlo. Devuelve null si no existe o si el backend no se lo muestra al administrador actual (ADMIN: solo ve
// lo que administra), asi que no se distingue entre ambos casos ni se muestra nada guardado antes.
export async function getAccessUser(userId: string, signal?: AbortSignal): Promise<AccessUser | null> {
  for (let page = 1; page <= MAX_DETAIL_PAGES; page += 1) {
    const result = await getAccessUsers({ page, pageSize: DETAIL_PAGE_SIZE }, signal);
    const found = result.data.find((user) => user.usuario_id === userId);

    if (found) {
      return found;
    }

    if (page >= result.total_pages) {
      return null;
    }
  }

  return null;
}

export interface JobTitles {
  available: boolean;
  data: { puesto_id: string; nombre: string; activo: boolean }[];
}

export const getJobTitles = () => request<JobTitles>("/job-titles", undefined, "No se pudieron cargar los puestos.");

export const createJobTitle = (nombre: string) => request<JobTitles>("/job-titles", json("POST", { nombre }), "No se pudo guardar el puesto.");

export const updateJobTitle = (puestoId: string, nombre: string, activo: boolean) =>
  request<JobTitles>(`/job-titles/${encodeURIComponent(puestoId)}`, json("PUT", { nombre, activo }), "No se pudo guardar el puesto.");

export const deactivateAccessUser = (usuarioId: string, confirmLastAdmin: boolean) =>
  request<{ organizaciones: number }>(`/users/${encodeURIComponent(usuarioId)}/deactivate`, json("POST", { confirm_last_admin: confirmLastAdmin }), "No se pudo desactivar al usuario.");

export const reactivateAccessUser = (usuarioId: string) =>
  request<{ organizaciones: number }>(`/users/${encodeURIComponent(usuarioId)}/reactivate`, json("POST", {}), "No se pudo reactivar al usuario.");

export const requestAccessUserDeletion = (usuarioId: string, confirmLastAdmin: boolean) =>
  request<{ status: string }>(`/users/${encodeURIComponent(usuarioId)}/deletion-request`, json("POST", { confirm_last_admin: confirmLastAdmin }), "No se pudo solicitar la eliminación.");

export const accessUserPhotoUrl = (usuarioId: string) => `${API_URL}/access/users/${encodeURIComponent(usuarioId)}/photo`;

export const updateAccessUser = (usuarioId: string, data: { nombre?: string; nombre_usuario?: string; puesto_id?: string; foto?: string; telefono?: string; email?: string; password?: string }) =>
  request<{ changed: string[] }>(`/users/${encodeURIComponent(usuarioId)}`, json("PUT", data), "No se pudieron guardar los datos del usuario.");

export interface NewUserData {
  nombre?: string;
  nombre_usuario?: string;
  puesto_id?: string;
  telefono?: string;
  foto?: string;
  password?: string;
  accesos?: { organizacion_id: string; rol: string; catalogo_ids: string[] }[];
}

export const createAccessUser = (email: string, data: NewUserData = {}) =>
  request<{
    usuario_id: string;
    email: string;
    created: boolean;
    domain_allowed: boolean;
    perfil_guardado?: boolean;
    avisos?: string[];
    accesos?: { organizacion_id: string; ok: boolean; message: string | null }[];
  }>(
    "/users",
    json("POST", { email, ...data }),
    "No se pudo agregar el usuario."
  );

export const grantOrganization = (input: { usuarioId: string; organizacionId: string; rol: string; catalogoIds: string[] }) =>
  request<{ usuario_organizacion_id: string; effective: boolean }>(
    "/organizations",
    json("POST", {
      usuario_id: input.usuarioId,
      organizacion_id: input.organizacionId,
      rol: input.rol,
      catalogo_ids: input.catalogoIds,
    }),
    "No se pudo conceder el acceso."
  );

export const changeRole = (input: { assignmentId: string; rol: string; catalogoIds: string[]; confirmLastAdmin: boolean; catalogosPorOrganizacion?: Record<string, string[]> }) =>
  request<{ unchanged: boolean; rol: string; organizaciones?: number }>(
    `/organizations/${encodeURIComponent(input.assignmentId)}`,
    json("PUT", {
      rol: input.rol,
      catalogo_ids: input.catalogoIds,
      confirm_last_admin: input.confirmLastAdmin,
      ...(input.catalogosPorOrganizacion ? { catalogos_por_organizacion: input.catalogosPorOrganizacion } : {}),
    }),
    "No se pudo cambiar el rol."
  );

export const revokeOrganization = (input: { assignmentId: string; confirmLastAdmin: boolean }) =>
  request<{ catalogs_revoked: number }>(
    `/organizations/${encodeURIComponent(input.assignmentId)}${input.confirmLastAdmin ? "?confirm_last_admin=true" : ""}`,
    { method: "DELETE" },
    "No se pudo revocar el acceso."
  );

export const addCatalogs = (input: { assignmentId: string; catalogoIds: string[] }) =>
  request<{ added: string[]; catalog_count: number }>(
    `/organizations/${encodeURIComponent(input.assignmentId)}/catalogs`,
    json("POST", { catalogo_ids: input.catalogoIds }),
    "No se pudieron agregar los catálogos."
  );

export const revokeCatalog = (input: { assignmentId: string; catalogoId: string }) =>
  request<{ catalog_count: number; effective: boolean }>(
    `/organizations/${encodeURIComponent(input.assignmentId)}/catalogs/${encodeURIComponent(input.catalogoId)}`,
    { method: "DELETE" },
    "No se pudo revocar el catálogo."
  );
