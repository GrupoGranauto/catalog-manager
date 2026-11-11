// Errores estables de la estructura de campos (batch, reorden, PUT de un campo). Modulo puro (sin React) para probarlo con `npm test`.
//
// Contrato real del backend (backend/app/services/field_structure.py, FieldStructureRejection): `detail` es un OBJETO `{ code, message, client_id?, field?, campo_id?, errors: [...] }` con el
// primer problema arriba y TODOS en `errors`. Un rechazo viejo (o de permisos) puede traer `detail` como texto u otro objeto con `message`. Nunca se muestra "[object Object]".

export const CODE_STRUCTURE_CONFLICT = "FIELD_STRUCTURE_CONFLICT";
export const CODE_ORDER_CONFLICT = "FIELD_ORDER_CONFLICT";
export const CODE_CONTROL_MISSING = "FIELD_STRUCTURE_CONTROL_MISSING";

export const MSG_STRUCTURE_CONFLICT =
  "La estructura de campos está siendo modificada o cambió desde que se inició la operación. Vuelve a cargar los campos e inténtalo de nuevo.";
export const MSG_ORDER_CONFLICT = "La estructura de campos cambió desde que fue cargada. Vuelve a cargar los campos e inténtalo de nuevo.";
export const MSG_CONTROL_MISSING = "El catálogo no tiene su registro de control de estructura. No se hizo ningún cambio; contacta a un administrador.";
export const MSG_REQUEST_FAILED = "No se pudo completar la operación";

export interface StructureIssue {
  code: string;
  message: string;
  client_id?: string;
  field?: string;
  campo_id?: string;
}

export type StructureFailure =
  // Otra operacion de estructura (alta, lote, reorden, PUT de orden) modifico o esta modificando los campos: se recarga y se pide revisar. Nunca se reintenta solo.
  | { kind: "structure-conflict"; message: string }
  // La pantalla trabajaba sobre un orden anterior (`expected` ya no coincide).
  | { kind: "order-conflict"; message: string }
  // El catalogo no tiene fila de control (estado de reparacion): no se hizo nada.
  | { kind: "control-missing"; message: string }
  // Errores de validacion con codigo estable, por campo (client_id) o generales.
  | { kind: "issues"; issues: StructureIssue[]; message: string }
  // Cualquier otro rechazo o fallo de red: se muestra el detalle real.
  | { kind: "global"; message: string; status?: number };

function asIssue(value: unknown): StructureIssue | null {
  if (!value || typeof value !== "object") {
    return null;
  }

  const item = value as Record<string, unknown>;

  if (typeof item.code !== "string") {
    return null;
  }

  const issue: StructureIssue = { code: item.code, message: typeof item.message === "string" ? item.message : MSG_REQUEST_FAILED };

  for (const key of ["client_id", "field", "campo_id"] as const) {
    if (typeof item[key] === "string") {
      issue[key] = item[key] as string;
    }
  }

  return issue;
}

// El texto del rechazo cuando `detail` no trae codigos: texto plano, o un objeto con `message`.
export function detailMessage(detail: unknown): string {
  if (typeof detail === "string" && detail.trim() !== "") {
    return detail;
  }

  if (detail && typeof detail === "object" && typeof (detail as { message?: unknown }).message === "string") {
    return (detail as { message: string }).message;
  }

  return MSG_REQUEST_FAILED;
}

// Clasifica la respuesta de error de una operacion de estructura. Los codigos de conflicto mandan sobre cualquier otro problema.
export function parseStructureFailure(status: number | undefined, body: unknown): StructureFailure {
  const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : undefined;
  const head = asIssue(detail);
  const listed = detail && typeof detail === "object" && Array.isArray((detail as { errors?: unknown }).errors) ? (detail as { errors: unknown[] }).errors : [];
  const issues = listed.map(asIssue).filter((item): item is StructureIssue => item !== null);

  if (issues.length === 0 && head) {
    issues.push(head);
  }

  const has = (code: string) => issues.some((item) => item.code === code);
  const messageOf = (code: string, fallback: string) => issues.find((item) => item.code === code)?.message || fallback;

  if (has(CODE_STRUCTURE_CONFLICT)) {
    return { kind: "structure-conflict", message: messageOf(CODE_STRUCTURE_CONFLICT, MSG_STRUCTURE_CONFLICT) };
  }

  if (has(CODE_ORDER_CONFLICT)) {
    return { kind: "order-conflict", message: messageOf(CODE_ORDER_CONFLICT, MSG_ORDER_CONFLICT) };
  }

  if (has(CODE_CONTROL_MISSING)) {
    return { kind: "control-missing", message: messageOf(CODE_CONTROL_MISSING, MSG_CONTROL_MISSING) };
  }

  if (issues.length > 0) {
    return { kind: "issues", issues, message: issues[0].message };
  }

  return { kind: "global", message: detailMessage(detail), status };
}
