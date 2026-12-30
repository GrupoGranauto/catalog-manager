// CAT-OBJETIVOS: puerto de datos de los planes y su adaptador a la API (contrato en docs/prototipos/cat-objetivos-contrato-api.md). Los componentes reciben el puerto: las pruebas y la
// evidencia visual usan dobles que viven en `tests/`, nunca en el producto.

import { authFetch } from "@/lib/authFetch";
import type { BlockState, Capability, CellKey, Configuration, Dimension, Member, PlanDetail, PlanIssue } from "@/lib/objectivePlans";

export class PlanApiError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

export interface Option { id: string; label: string }
export interface Destination { proyecto: string; dataset: string }
export interface CalendarTable { disponible: boolean; tabla: string }
export type CalendarSplit = "meses" | "semanas";
export interface PendingApproval { period: string; block: string; draft_version: number; digest: string; capturers: string[] }

export interface HistoryRow {
  lote_id: string;
  periodo: string;
  bloque: string;
  miembro_1: string;
  miembro_2: string | null;
  indicador: string;
  version: number;
  estado: string;
  valor: string | null;
  motivo: string;
  publicado_por: string;
  aprobado_por: string | null;
  fecha_publicacion: string;
  // Nombres congelados al publicar.
  instantanea_1?: string | null;
  instantanea_2?: string | null;
  indicador_nombre?: string | null;
  publicado_por_nombre?: string | null;
}

export interface DraftInput {
  base_version: number;
  changes: { members: string[]; indicator: string; value: string | null }[];
  correction_reason: string | null;
  reasons: Record<string, string> | null;
}

export interface ObjectivePlansPort {
  // Publicar y anular siguen apagados mientras no se acredite la atomicidad real.
  readonly publicationEnabled: boolean;
  destinations(organizationId: string): Promise<Destination[]>;
  catalogs(organizationId: string): Promise<Option[]>;
  catalogFields(catalogId: string): Promise<Option[]>;
  people(organizationId: string): Promise<(Option & { editor: boolean })[]>;
  // Tabla de dias de la organizacion y los periodos que salen de ella. `from` = "AAAA-MM".
  calendarTable(organizationId: string): Promise<CalendarTable>;
  saveCalendarTable(organizationId: string, table: string): Promise<CalendarTable>;
  calendarPeriods(organizationId: string, from: string, months: number, split: CalendarSplit): Promise<{ key: string; start: string; end: string }[]>;
  // Llaves vigentes de una dimension (nucleo de CAT-LOOKUP).
  members(planId: string, dimension: Dimension): Promise<Member[]>;
  create(organizationId: string, name: string, dataset: string, configuration: Configuration): Promise<{ plan_id: string }>;
  detail(planId: string): Promise<PlanDetail>;
  reconfigure(planId: string, configuration: Configuration): Promise<{ version: number }>;
  setPermissions(organizationId: string, userId: string, planId: string, capabilities: Capability[]): Promise<void>;
  block(planId: string, period: string, block: string): Promise<BlockState>;
  checks(planId: string, period: string, block: string): Promise<PlanIssue[]>;
  pending(planId: string): Promise<PendingApproval[]>;
  history(planId: string, period: string, block: string): Promise<{ total: number; versiones: HistoryRow[] }>;
  // Guardar publica en la misma escritura; `publicado` es falso si la publicacion esta apagada o no habia nada nuevo.
  saveDraft(planId: string, period: string, block: string, input: DraftInput, idempotencyKey: string): Promise<{ draft_version: number; publicado: boolean; celdas: number }>;
  // Personas agregadas a este plan; `todos` = agregada a todos los planes de la organizacion.
  planUsers(planId: string): Promise<{ usuario_id: string; todos: boolean }[]>;
  approve(planId: string, period: string, block: string, draftVersion: number, digest: string): Promise<void>;
  publish(planId: string, period: string, block: string, idempotencyKey: string, draftVersion: number, digest: string): Promise<void>;
  approveReopen(planId: string, period: string, reason: string): Promise<void>;
  reopen(planId: string, period: string, reason: string): Promise<void>;
  approveVoid(planId: string, cell: CellKey, reason: string): Promise<void>;
  voidCell(planId: string, cell: CellKey, reason: string, idempotencyKey: string): Promise<void>;
}

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const part = encodeURIComponent;

async function call<T>(path: string, method = "GET", body?: unknown, headers: Record<string, string> = {}): Promise<T> {
  const response = await authFetch(`${API_URL}${path}`, {
    method,
    headers: body === undefined ? headers : { "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);

  if (!response.ok) {
    const detail = data?.detail;

    throw new PlanApiError(detail?.code ?? "PLAN_REQUEST_FAILED", detail?.message ?? "No se pudo completar la operación.", response.status);
  }

  return data as T;
}

const plan = (planId: string) => `/objective-plans/${part(planId)}`;
const blockPath = (planId: string, period: string, block: string) => `${plan(planId)}/periods/${part(period)}/blocks/${part(block)}`;

export const objectivePlansApi: ObjectivePlansPort = {
  publicationEnabled: false,

  destinations: (organizationId) => call(`/objective-plans/destinations?organizacion_id=${part(organizationId)}`),
  catalogs: async (organizationId) =>
    (await call<{ data: { catalogo_id: string; nombre: string }[] }>(`/catalogs?organization_id=${part(organizationId)}`)).data.map((item) => ({ id: item.catalogo_id, label: item.nombre })),
  catalogFields: async (catalogId) =>
    (await call<{ fields: { campo_id: string; etiqueta?: string; nombre_campo: string }[] }>(`/catalogs/${part(catalogId)}/schema`)).fields.map((item) => ({
      id: item.campo_id,
      label: item.etiqueta || item.nombre_campo,
    })),
  // Solo para quien configura: identificador y nombre de las personas con acceso a la organizacion.
  people: async (organizationId) =>
    (await call<{ usuario_id: string; nombre: string | null; editor?: boolean }[]>(`/objective-plans/people?organizacion_id=${part(organizationId)}`)).map((item) => ({
      id: item.usuario_id,
      label: item.nombre || item.usuario_id,
      editor: item.editor === true,
    })),
  calendarTable: (organizationId) => call(`/objective-plans/calendar-table?organizacion_id=${part(organizationId)}`),
  saveCalendarTable: (organizationId, table) => call("/objective-plans/calendar-table", "PUT", { organizacion_id: organizationId, tabla: table }),
  calendarPeriods: (organizationId, from, months, split) =>
    call(`/objective-plans/calendar?organizacion_id=${part(organizationId)}&desde=${part(from)}&meses=${months}&dividir=${split}`),
  members: (planId, dimension) => call(`${plan(planId)}/dimensions/${part(dimension.key)}/members`),
  create: (organizationId, name, dataset, configuration) => call("/objective-plans", "POST", { organizacion_id: organizationId, nombre: name, dataset, configuracion: configuration }),
  detail: (planId) => call(plan(planId)),
  reconfigure: (planId, configuration) => call(`${plan(planId)}/configuration`, "PUT", configuration),
  setPermissions: async (organizationId, userId, planId, capabilities) => {
    await call("/objective-plans/permissions", "PUT", { organizacion_id: organizationId, usuario_id: userId, plan_id: planId, capacidades: capabilities });
  },
  block: (planId, period, block) => call(blockPath(planId, period, block)),
  checks: (planId, period, block) => call(`${blockPath(planId, period, block)}/checks`),
  pending: (planId) => call(`${plan(planId)}/pending-approvals`),
  history: (planId, period, block) => call(`${plan(planId)}/history?periodo=${part(period)}&bloque=${part(block)}&limit=500`),
  saveDraft: (planId, period, block, input, idempotencyKey) => call(`${blockPath(planId, period, block)}/draft`, "PUT", input, { "Idempotency-Key": idempotencyKey }),
  planUsers: (planId) => call(`${plan(planId)}/users`),
  approve: async (planId, period, block, draftVersion, digest) => {
    await call(`${blockPath(planId, period, block)}/approval`, "POST", { draft_version: draftVersion, digest });
  },
  publish: async (planId, period, block, idempotencyKey, draftVersion, digest) => {
    await call(`${blockPath(planId, period, block)}/publish`, "POST", { draft_version: draftVersion, digest }, { "Idempotency-Key": idempotencyKey });
  },
  approveReopen: async (planId, period, reason) => {
    await call(`${plan(planId)}/periods/${part(period)}/reopen-approval`, "POST", { reason });
  },
  reopen: async (planId, period, reason) => {
    await call(`${plan(planId)}/periods/${part(period)}/reopen`, "POST", { reason });
  },
  approveVoid: async (planId, cell, reason) => {
    await call(`${plan(planId)}/void-approvals`, "POST", { cell, reason });
  },
  voidCell: async (planId, cell, reason, idempotencyKey) => {
    await call(`${plan(planId)}/voids`, "POST", { cell, reason }, { "Idempotency-Key": idempotencyKey });
  },
};
