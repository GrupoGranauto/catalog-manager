// Doble SINTETICO del puerto de planes, solo para la evidencia visual y las pruebas locales. No se importa desde `src/`, asi que no entra en la aplicacion. No replica el modelo del
// backend: responde lo suficiente para dibujar los flujos. `members` sustituye la lectura de CAT-LOOKUP con llaves inventadas.

import { PlanApiError, type HistoryRow, type ObjectivePlansPort } from "@/lib/objectivePlanApi";
import { cellId, type BlockState, type Capability, type CellValue, type PlanDetail } from "@/lib/objectivePlans";

export const PEOPLE = [
  { id: "ana", label: "Ana Demo", editor: true },
  { id: "beto", label: "Beto Demo", editor: false },
  { id: "carla", label: "Carla Demo", editor: true },
  { id: "pau", label: "Pau Demo", editor: true },
];

const EDITOR: Capability[] = ["ver", "capturar", "publicar"];
const ADMIN: Capability[] = [...EDITOR, "configurar", "anular", "corregir_cerrado"];

export const SESSIONS: Record<string, { capabilities: Capability[]; admin: boolean }> = {
  // Editores agregados al plan (ven y capturan), administradores (todo) y una persona de solo lectura.
  ana: { capabilities: EDITOR, admin: false },
  carla: { capabilities: EDITOR, admin: false },
  beto: { capabilities: ADMIN, admin: true },
  mix: { capabilities: ADMIN, admin: true },
  vera: { capabilities: ["ver"], admin: false },
};

const MEMBERS: Record<string, { key: string; label: string }[]> = {
  dim1: [{ key: "s1", label: "Centro demo" }, { key: "s2", label: "Norte demo" }],
  dim2: [{ key: "m1", label: "Modelo A" }, { key: "m2", label: "Modelo B" }],
};

const cell = (period: string, block: string, member1: string, member2: string, value: string): CellValue => ({
  key: { period, block, members: [member1, member2], indicator: "unidades" },
  value,
  version: 1,
});

export interface DoubleOptions {
  session: string;
  // "captura": sin borrador · "revision": borrador de Ana sin publicar · "completo": borrador sin llaves faltantes · "conflicto": el primer guardado devuelve 409.
  scenario?: string;
  publicationEnabled?: boolean;
}

export function createPlanDouble({ session, scenario = "captura", publicationEnabled = false }: DoubleOptions): ObjectivePlansPort {
  const detail: PlanDetail = {
    plan_id: "plan-demo",
    nombre: "Plan demo",
    organizacion_id: "org-demo",
    destino: { proyecto: "base-maestra-gn", dataset: "int_objetivos" },
    aprobadores: ["beto", "carla"],
    capacidades: SESSIONS[session].capabilities,
    configuracion: {
      version: 1,
      dimensions: [
        { key: "dim1", label: "Sucursal", catalog_id: "cat-sucursales", label_field_id: "nombre" },
        { key: "dim2", label: "Modelo", catalog_id: "cat-modelos", label_field_id: "nombre" },
      ],
      indicators: [{ key: "unidades", label: "Unidades", value_type: "entero", minimum: "0", maximum: null }],
      blocks: [
        { key: "sucursal", label: "Por sucursal", indicators: ["unidades"] },
        { key: "canal", label: "Por canal", indicators: ["unidades"] },
      ],
      calendar_version: "1",
      calendar_timezone: "America/Hermosillo",
      approvers: ["beto", "carla"],
      reconciliations: [{ block: "sucursal", against_block: "canal", indicator: "unidades", tolerance: "0" }],
      variation_warning: "0.5",
      periods: [
        { key: "2030-01", start: "2030-01-01", end: "2030-01-31", calendar_version: "1", closed: false },
        { key: "2029-12", start: "2029-12-01", end: "2029-12-31", calendar_version: "1", closed: true },
        { key: "2029-11", start: "2029-11-01", end: "2029-11-30", calendar_version: "1", closed: true },
      ],
    },
  };

  // Para la evidencia de periodo cerrado: solo quedan los periodos cerrados y el primero se selecciona.
  if (scenario === "cerrado") detail.configuracion.periods = detail.configuracion.periods.filter((item) => item.closed);

  const published = (period: string, block: string): CellValue[] => {
    if (period === "2029-11") return [];
    // Falta una llave (s2, m2) para mostrar ausencia frente a cero real (s2, m1).
    const values = block === "sucursal" ? [["s1", "m1", "40"], ["s1", "m2", "25"], ["s2", "m1", "0"]] : [["s1", "m1", "40"], ["s1", "m2", "25"], ["s2", "m1", "10"], ["s2", "m2", "5"]];

    return values.map(([a, b, value]) => cell(period, block, a, b, value));
  };

  const drafts = new Map<string, BlockState>();
  let conflictPending = scenario === "conflicto";

  const state = (period: string, block: string): BlockState => {
    const id = `${period}|${block}`;
    let found = drafts.get(id);

    if (!found) {
      const seeded = block === "sucursal" && period === "2030-01" && ["revision", "completo"].includes(scenario);

      found = {
        draft_version: seeded ? 1 : 0,
        digest: "0".repeat(64),
        approved_by: "",
        capturers: seeded ? ["ana"] : [],
        correction_reason: "",
        reasons: seeded ? { unidades: "Traspaso inventado entre canales" } : {},
        values: seeded ? [cell(period, block, "s1", "m1", "70"), ...(scenario === "completo" ? [cell(period, block, "s2", "m2", "5")] : [])] : [],
        published: committed.get(id) ?? published(period, block),
      };
      drafts.set(id, found);
    }

    return structuredClone(found);
  };

  const added = new Set(["ana"]);
  const committed = new Map<string, CellValue[]>();
  const log: HistoryRow[] = [{
    lote_id: "l1", periodo: "2030-01", bloque: "sucursal", miembro_1: "s1", miembro_2: "m1", indicador: "unidades", version: 1, estado: "PUBLICADA", valor: "40", motivo: "",
    publicado_por: "pau", publicado_por_nombre: "Pau Demo", aprobado_por: "", fecha_publicacion: "2030-01-02T18:00:00+00:00",
  }];

  const fail = (code: string, text: string, status = 409) => {
    throw new PlanApiError(code, text, status);
  };

  return {
    publicationEnabled,
    destinations: async () => [{ proyecto: "base-maestra-gn", dataset: "int_objetivos" }],
    catalogs: async () => [{ id: "cat-sucursales", label: "Sucursales demo" }, { id: "cat-modelos", label: "Modelos demo" }],
    catalogFields: async () => [{ id: "nombre", label: "Nombre" }],
    people: async () => PEOPLE,
    calendarTable: async () => ({ disponible: false, tabla: "" }),
    saveCalendarTable: async (_organization, table) => ({ disponible: true, tabla: table }),
    calendarPeriods: async () => [],
    members: async (_plan, dimension) => MEMBERS[dimension.key] ?? [],
    create: async () => ({ plan_id: "plan-demo" }),
    detail: async () => structuredClone(detail),
    reconfigure: async (_plan, configuration) => {
      detail.configuracion = configuration;

      return { version: configuration.version };
    },
    setPermissions: async (_organization, userId, _plan, capabilities) => {
      if (capabilities.length) added.add(userId);
      else added.delete(userId);
    },
    planUsers: async () => [...added].map((usuario_id) => ({ usuario_id, todos: false })),
    block: async (_plan, period, block) => state(period, block),
    checks: async (_plan, period, block) => {
      const current = state(period, block);
      const complete = current.values.some((item) => item.key.members.join() === "s2,m2");
      const issues = block === "sucursal" && period !== "2029-11" && !complete ? [{ code: "MISSING", blocking: true, cell: { period, block, members: ["s2", "m2"], indicator: "unidades" } }] : [];

      return current.values.some((item) => item.value === "70") ? [...issues, { code: "VARIATION", blocking: false, cell: current.values[0].key }] : issues;
    },
    pending: async () => {
      const current = state("2030-01", "sucursal");

      return current.values.length && !current.approved_by ? [{ period: "2030-01", block: "sucursal", draft_version: current.draft_version, digest: current.digest, capturers: current.capturers }] : [];
    },
    history: async () => ({ total: log.length, versiones: structuredClone(log) }),
    saveDraft: async (_plan, period, block, input) => {
      const current = state(period, block);

      if (conflictPending) {
        conflictPending = false;
        drafts.set(`${period}|${block}`, { ...current, draft_version: current.draft_version + 1, capturers: ["carla"], values: [cell(period, block, "s1", "m1", "55")] });
        fail("PLAN_DRAFT_CONFLICT", "Otra sesión guardó este borrador. Revisa los cambios antes de guardar.");
      }

      if (input.base_version !== current.draft_version) fail("PLAN_DRAFT_CONFLICT", "Otra sesión guardó este borrador. Revisa los cambios antes de guardar.");

      const values = new Map(current.values.map((item) => [cellId(item.key), item]));

      for (const change of input.changes) {
        const key = { period, block, members: change.members, indicator: change.indicator };

        if (change.value === null) values.delete(cellId(key));
        else values.set(cellId(key), { key, value: change.value });
      }

      const next = { ...current, draft_version: current.draft_version + 1, approved_by: "", capturers: [...new Set([...current.capturers, session])], values: [...values.values()],
        reasons: input.reasons ?? current.reasons, correction_reason: input.correction_reason ?? current.correction_reason };

      if (!publicationEnabled) {
        drafts.set(`${period}|${block}`, next);

        return { draft_version: next.draft_version, publicado: false, celdas: 0 };
      }

      const live = new Map(current.published.map((item) => [cellId(item.key), item]));

      for (const item of next.values) live.set(cellId(item.key), { ...item, version: (live.get(cellId(item.key))?.version ?? 0) + 1 });

      committed.set(`${period}|${block}`, [...live.values()]);

      for (const item of next.values) {
        log.unshift({
          lote_id: `l${log.length + 1}`, periodo: period, bloque: block, miembro_1: item.key.members[0], miembro_2: item.key.members[1], indicador: item.key.indicator,
          version: live.get(cellId(item.key))!.version!, estado: "PUBLICADA", valor: item.value, motivo: next.correction_reason, publicado_por: session,
          publicado_por_nombre: PEOPLE.find((person) => person.id === session)?.label ?? session, aprobado_por: "", fecha_publicacion: new Date().toISOString(),
        });
      }
      drafts.set(`${period}|${block}`, { ...next, values: [], published: [...live.values()] });

      return { draft_version: next.draft_version, publicado: true, celdas: next.values.length };
    },
    approve: async (_plan, period, block) => {
      drafts.set(`${period}|${block}`, { ...state(period, block), approved_by: session });
    },
    publish: async () => {
      if (!publicationEnabled) fail("PLAN_PUBLICATION_BLOCKED", "La publicación de planes está bloqueada hasta validar la concurrencia real.");
    },
    approveReopen: async () => {},
    reopen: async () => {},
    approveVoid: async () => {},
    voidCell: async () => {
      if (!publicationEnabled) fail("PLAN_PUBLICATION_BLOCKED", "La publicación de planes está bloqueada hasta validar la concurrencia real.");
    },
  };
}
