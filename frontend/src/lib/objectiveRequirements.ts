// Requisitos minimos de un catalogo de OBJETIVOS para la interfaz. Modulo puro (sin React) para probarlo con `npm test`.
//
// Espejo de backend/app/services/objective_integrity.py (la UNICA fuente de verdad es el backend; esto solo anticipa para la experiencia de uso, y el backend rechaza igual con 409).
// Un catalogo de objetivos cumple si tiene >= 1 STRING, >= 1 DATE y >= 1 NUMERIC, todos NORMALES y ACTIVOS. NO cuentan: campos calculados, inactivos, INT64, FLOAT64, BOOL, DATETIME,
// TIMESTAMP, IMAGEN ni ningun otro tipo. El nombre, el orden, `obligatorio` y los identificadores no influyen.
//
// Proteccion DINAMICA: ningun campo es protegido por si mismo. Una operacion se rechaza solo si deja SIN ningun campo contable a un tipo requerido que hoy tiene al menos uno; un requisito que
// ya faltaba no bloquea (el catalogo se configura de forma incremental).
import type { FieldRow } from "@/lib/fieldBuilder";
import { fieldTypeShort } from "@/lib/fieldTypes";

export const REQUIRED_TYPES = ["STRING", "DATE", "NUMERIC"] as const;

export type RequiredType = (typeof REQUIRED_TYPES)[number];

// Forma minima de un campo: persistido (metadata) o borrador.
export interface RequirementField {
  campo_id?: string;
  tipo: string;
  activo?: boolean;
  calculado?: boolean;
  calculo?: unknown;
}

const normalizeType = (value: unknown) => (typeof value === "string" ? value.trim().toUpperCase() : "");

// El tipo requerido que este campo satisface, o null si no cuenta (inactivo, calculado o de otro tipo).
export function satisfiedType(field: RequirementField): RequiredType | null {
  const calculated = field.calculado === true || (field.calculo !== null && typeof field.calculo === "object");
  const type = normalizeType(field.tipo);

  if (field.activo === false || calculated || !(REQUIRED_TYPES as readonly string[]).includes(type)) {
    return null;
  }

  return type as RequiredType;
}

export interface RequirementItem {
  type: RequiredType;
  label: string;
  count: number;
  met: boolean;
}

export interface RequirementsResult {
  counts: Record<RequiredType, number>;
  missing: RequiredType[];
  isValid: boolean;
  items: RequirementItem[];
}

export function evaluateRequirements(fields: readonly RequirementField[]): RequirementsResult {
  const counts: Record<RequiredType, number> = { STRING: 0, DATE: 0, NUMERIC: 0 };

  for (const field of fields) {
    const type = satisfiedType(field);

    if (type !== null) {
      counts[type] += 1;
    }
  }

  const items = REQUIRED_TYPES.map((type) => ({ type, label: fieldTypeShort(type), count: counts[type], met: counts[type] >= 1 }));
  const missing = items.filter((item) => !item.met).map((item) => item.type);

  return { counts, missing, isValid: missing.length === 0, items };
}

// Campos persistidos + borradores del constructor (un borrador ya creado cuenta una sola vez: por su campo_id real; uno sin nombre no cuenta). Reordenar no cambia nada: el orden no entra en la regla.
export function withDrafts(existing: readonly RequirementField[], rows: readonly FieldRow[]): RequirementField[] {
  const known = new Set(existing.map((field) => field.campo_id).filter((id): id is string => typeof id === "string"));
  // Un borrador sin nombre todavia no es un campo (es el espacio en blanco que trae el constructor): no cuenta hasta que se le pone nombre.
  const drafts: RequirementField[] = rows
    .filter((row) => row.status === "done" || row.nombre_campo.trim() !== "")
    .filter((row) => !(row.status === "done" && row.campoId && known.has(row.campoId)))
    .map((row) => ({ campo_id: row.campoId, tipo: row.tipo, activo: true, calculado: row.kind === "calculated" }));

  return [...existing, ...drafts];
}

// Campos que HOY son el unico contable de su tipo requerido: { campo_id: tipo }. Condicion derivada del estado (no una bandera del campo): con dos DATE ninguno aparece; al quedar uno, aparece.
export function uniqueRequiredFields(fields: readonly RequirementField[]): Map<string, RequiredType> {
  const byType: Record<RequiredType, RequirementField[]> = { STRING: [], DATE: [], NUMERIC: [] };

  for (const field of fields) {
    const type = satisfiedType(field);

    if (type !== null) {
      byType[type].push(field);
    }
  }

  const result = new Map<string, RequiredType>();

  for (const type of REQUIRED_TYPES) {
    const only = byType[type];

    if (only.length === 1 && typeof only[0].campo_id === "string") {
      result.set(only[0].campo_id, type);
    }
  }

  return result;
}

// El tipo requerido que se PERDERIA (primero en el orden STRING, DATE, NUMERIC) si el campo se elimina (`newType` = null) o cambia a `newType`; null si no se pierde ninguno. Un requisito que
// ya faltaba antes no cuenta como perdido.
export function lostRequirement(fields: readonly RequirementField[], campoId: string, newType: string | null): RequiredType | null {
  const before = evaluateRequirements(fields).counts;
  const after = evaluateRequirements(
    fields.flatMap((field) => {
      if (field.campo_id !== campoId) {
        return [field];
      }

      return newType === null ? [] : [{ ...field, tipo: newType }];
    }),
  ).counts;

  return REQUIRED_TYPES.find((type) => before[type] >= 1 && after[type] < 1) ?? null;
}

// Tipos a los que NO se puede cambiar este campo porque dejarian un requisito en cero: { tipo: tipo_requerido_que_se_perderia }. Vacio si el campo no es el unico de su tipo.
export function blockedTypeChanges(fields: readonly RequirementField[], campoId: string, candidates: readonly string[]): Map<string, RequiredType> {
  const blocked = new Map<string, RequiredType>();

  for (const candidate of candidates) {
    const lost = lostRequirement(fields, campoId, candidate);

    if (lost !== null) {
      blocked.set(candidate, lost);
    }
  }

  return blocked;
}
