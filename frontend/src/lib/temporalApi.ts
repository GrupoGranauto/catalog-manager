"use client";

// Llamadas del historial por vigencia (cliente). Delgadas a proposito: la logica de decision esta en catalogVigencia.ts y los errores en temporalErrors.ts.
// Cada operacion devuelve `{ ok: true, data }` o `{ ok: false, failure }` (nunca lanza por un rechazo del backend).

import { authFetch } from "@/lib/authFetch";
import type { EntityHistory } from "@/lib/catalogVigencia";
import { readTemporalFailure, type TemporalFailure } from "@/lib/temporalErrors";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export type TemporalResult<T> = { ok: true; data: T } | { ok: false; failure: TemporalFailure };

async function run<T>(path: string, init: RequestInit | undefined, fallback: string): Promise<TemporalResult<T>> {
  try {
    const response = await authFetch(`${API_URL}${path}`, init);

    if (!response.ok) {
      return { ok: false, failure: await readTemporalFailure(response, fallback) };
    }

    return { ok: true, data: (await response.json()) as T };
  } catch (error) {
    // Fallo de red (authFetch ya lo traduce): sin codigo temporal.
    return {
      ok: false,
      failure: { kind: "other", code: null, message: error instanceof Error ? error.message : fallback, status: 0, rows: [], errors: [], errorCount: 0 },
    };
  }
}

const json = (method: string, body: unknown): RequestInit => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const base = (catalogId: string, entityId: string) => `/catalogs/${encodeURIComponent(catalogId)}/entities/${encodeURIComponent(entityId)}`;

export const fetchHistory = (catalogId: string, entityId: string) => run<EntityHistory>(`${base(catalogId, entityId)}/history`, undefined, "No se pudo cargar el historial");

export const postNewVersion = (catalogId: string, entityId: string, body: Record<string, unknown>) =>
  run<Record<string, unknown>>(`${base(catalogId, entityId)}/versions`, json("POST", body), "No se pudo crear la nueva vigencia");

export const postClose = (catalogId: string, entityId: string, body: Record<string, unknown>) =>
  run<Record<string, unknown>>(`${base(catalogId, entityId)}/close`, json("POST", body), "No se pudo dar de baja");

export const postReactivate = (catalogId: string, entityId: string, body: Record<string, unknown>) =>
  run<Record<string, unknown>>(`${base(catalogId, entityId)}/reactivate`, json("POST", body), "No se pudo reingresar");
