// «Conceder acceso» a varias organizaciones a la vez. Modulo puro (sin React ni red) para probarlo con `npm test`.
//
// No hay endpoint nuevo: cada organizacion se concede con la peticion de SIEMPRE (POST /access/organizations, un usuario + una organizacion + un rol + sus catalogos), una tras otra.
// Las reglas son las de hoy aplicadas por organizacion: el rol es UNO para todas; VIEWER/EDITOR necesitan al menos un catalogo EN CADA organizacion; ADMIN no lleva catalogos.
// Que organizaciones y catalogos se ofrecen lo decide el backend (/access/options); aqui nunca se mezclan los catalogos de organizaciones distintas.

export interface GrantOrganizationOption {
  organizacion_id: string;
  nombre: string;
  catalogs: { catalogo_id: string; nombre: string }[];
}

export interface GrantSelection {
  // Organizaciones elegidas, sin repetir y en el orden en que se eligieron.
  organizationIds: string[];
  // Catalogos elegidos POR organizacion (nunca ids sueltos mezclados).
  catalogsByOrganization: Record<string, string[]>;
}

export const EMPTY_SELECTION: GrantSelection = { organizationIds: [], catalogsByOrganization: {} };

export const MSG_SELECT_ORGANIZATION = "Selecciona al menos una organización.";
export const MSG_NO_ACTIVE_CATALOGS = "Esta organización no tiene catálogos activos.";

export function selectOrganization(selection: GrantSelection, id: string): GrantSelection {
  return selection.organizationIds.includes(id) ? selection : { ...selection, organizationIds: [...selection.organizationIds, id] };
}

// Quitar una organizacion elimina tambien SUS catalogos elegidos: no queda estado huerfano.
export function removeOrganization(selection: GrantSelection, id: string): GrantSelection {
  const { [id]: _removed, ...rest } = selection.catalogsByOrganization;

  void _removed;

  return { organizationIds: selection.organizationIds.filter((item) => item !== id), catalogsByOrganization: rest };
}

export function toggleOrganization(selection: GrantSelection, id: string): GrantSelection {
  return selection.organizationIds.includes(id) ? removeOrganization(selection, id) : selectOrganization(selection, id);
}

export function setOrganizationCatalogs(selection: GrantSelection, id: string, catalogIds: string[]): GrantSelection {
  if (!selection.organizationIds.includes(id)) {
    return selection;
  }

  return { ...selection, catalogsByOrganization: { ...selection.catalogsByOrganization, [id]: catalogIds } };
}

// Aplica la lista de organizaciones que devuelve el selector multiple: sin repetidas, y las que se quitaron pierden tambien sus catalogos.
export function applyOrganizationIds(selection: GrantSelection, nextIds: readonly string[]): GrantSelection {
  const unique = nextIds.filter((id, index) => nextIds.indexOf(id) === index);
  const removed = selection.organizationIds.filter((id) => !unique.includes(id));
  const withoutRemoved = removed.reduce((current, id) => removeOrganization(current, id), selection);

  return unique.reduce((current, id) => selectOrganization(current, id), withoutRemoved);
}

// Cambiar de rol vacia los catalogos (como hoy) pero conserva las organizaciones.
export function clearCatalogs(selection: GrantSelection): GrantSelection {
  return { ...selection, catalogsByOrganization: {} };
}

// Deja solo organizaciones que siguen disponibles (p. ej. tras conceder o refrescar) y descarta sus catalogos huerfanos.
export function keepOnly(selection: GrantSelection, validIds: readonly string[]): GrantSelection {
  return selection.organizationIds.reduce((current, id) => (validIds.includes(id) ? current : removeOrganization(current, id)), selection);
}

export interface GrantEntry {
  organizacionId: string;
  nombre: string;
  catalogoIds: string[];
}

export interface GrantPlan {
  entries: GrantEntry[];
  // Con rol VIEWER/EDITOR, una organizacion sin catalogos activos no se puede conceder: se omite SIN bloquear a las demas.
  skipped: { organizacionId: string; nombre: string }[];
  // Lo que impide conceder (null = se puede enviar).
  problem: string | null;
}

export function planGrants(input: { scoped: boolean; organizations: readonly GrantOrganizationOption[]; selection: GrantSelection }): GrantPlan {
  const { scoped, organizations, selection } = input;
  const selected = selection.organizationIds
    .map((id) => organizations.find((org) => org.organizacion_id === id))
    .filter((org): org is GrantOrganizationOption => org !== undefined);

  if (selected.length === 0) {
    return { entries: [], skipped: [], problem: MSG_SELECT_ORGANIZATION };
  }

  const entries: GrantEntry[] = [];
  const skipped: GrantPlan["skipped"] = [];
  const missing: string[] = [];

  for (const org of selected) {
    if (!scoped) {
      entries.push({ organizacionId: org.organizacion_id, nombre: org.nombre, catalogoIds: [] });
      continue;
    }

    if (org.catalogs.length === 0) {
      skipped.push({ organizacionId: org.organizacion_id, nombre: org.nombre });
      continue;
    }

    // Solo catalogos que de verdad pertenecen a ESTA organizacion.
    const own = new Set(org.catalogs.map((catalog) => catalog.catalogo_id));
    const chosen = (selection.catalogsByOrganization[org.organizacion_id] ?? []).filter((id) => own.has(id));

    if (chosen.length === 0) {
      missing.push(org.nombre);
      continue;
    }

    entries.push({ organizacionId: org.organizacion_id, nombre: org.nombre, catalogoIds: chosen });
  }

  if (missing.length > 0) {
    return { entries, skipped, problem: `Selecciona al menos un catálogo en: ${missing.join(", ")}.` };
  }

  if (entries.length === 0) {
    return { entries, skipped, problem: "Ninguna de las organizaciones seleccionadas tiene catálogos activos." };
  }

  return { entries, skipped, problem: null };
}

export interface GrantResult {
  organizacionId: string;
  nombre: string;
  ok: boolean;
  error?: string;
}

// Una peticion por organizacion, EN ORDEN y una sola vez cada una; un fallo no detiene a las demas y se registra por organizacion.
export async function runGrants(entries: readonly GrantEntry[], grant: (entry: GrantEntry) => Promise<unknown>, describeError: (error: unknown) => string): Promise<GrantResult[]> {
  const results: GrantResult[] = [];

  for (const entry of entries) {
    try {
      await grant(entry);
      results.push({ organizacionId: entry.organizacionId, nombre: entry.nombre, ok: true });
    } catch (error) {
      results.push({ organizacionId: entry.organizacionId, nombre: entry.nombre, ok: false, error: describeError(error) });
    }
  }

  return results;
}

export interface GrantSummary {
  kind: "success" | "partial" | "failure";
  message: string;
  failed: GrantResult[];
  succeededIds: string[];
}

const plural = (count: number) => (count === 1 ? "1 organización" : `${count} organizaciones`);

export function summarizeGrants(results: readonly GrantResult[], skipped: GrantPlan["skipped"] = []): GrantSummary {
  const succeeded = results.filter((result) => result.ok);
  const failed = results.filter((result) => !result.ok);
  const succeededIds = succeeded.map((result) => result.organizacionId);
  const omitted = skipped.length > 0 ? ` Omitidas por no tener catálogos activos: ${skipped.map((item) => item.nombre).join(", ")}.` : "";

  if (failed.length === 0) {
    return { kind: "success", message: `Acceso concedido correctamente en ${plural(succeeded.length)}.${omitted}`, failed, succeededIds };
  }

  if (succeeded.length === 0) {
    return { kind: "failure", message: `No se pudo conceder el acceso en ${failed.length === 1 ? "la organización" : "ninguna organización"}.${omitted}`, failed, succeededIds };
  }

  return { kind: "partial", message: `Se concedió acceso en ${succeeded.length} de ${results.length} organizaciones. No se pudo completar:${omitted}`, failed, succeededIds };
}
