// Errores estables de la estructura de campos (batch, reorden, PUT de un campo). Modulo puro (sin React) para probarlo con `npm test`.
//
// Contrato real del backend (backend/app/services/field_structure.py, FieldStructureRejection): `detail` es un OBJETO `{ code, message, client_id?, field?, campo_id?, errors: [...] }` con el
// primer problema arriba y TODOS en `errors`. Un rechazo viejo (o de permisos) puede traer `detail` como texto u otro objeto con `message`. Nunca se muestra "[object Object]".

export const CODE_STRUCTURE_CONFLICT = "FIELD_STRUCTURE_CONFLICT";
export const CODE_ORDER_CONFLICT = "FIELD_ORDER_CONFLICT";
export const CODE_CONTROL_MISSING = "FIELD_STRUCTURE_CONTROL_MISSING";

// Integridad de un catalogo de OBJETIVOS (backend/app/services/objective_rules.py): `detail = {code, message, required_type?, campo_id?, missing_types?}` con HTTP 409. Se mapean por CODIGO y
// por sus datos estructurados (nunca por el texto del mensaje).
export const CODE_OBJECTIVE_REQUIRED_FIELD = "OBJECTIVE_REQUIRED_FIELD";
export const CODE_OBJECTIVE_REQUIREMENTS_UNMET = "OBJECTIVE_REQUIREMENTS_UNMET";
export const CODE_CATALOG_TYPE_INVALID = "CATALOG_TYPE_INVALID";
export const CODE_OBJECTIVE_IMAGES_NOT_ALLOWED = "OBJECTIVE_IMAGES_NOT_ALLOWED";
export const CODE_CATALOG_TYPE_IMPORT_NOT_SUPPORTED = "CATALOG_TYPE_IMPORT_NOT_SUPPORTED";

export const MSG_OBJECTIVE_UNMET = "El catálogo aún no cumple los campos mínimos para crear la tabla.";
export const MSG_CATALOG_TYPE_INVALID = "El tipo de catálogo no es válido. Vuelve a elegirlo e inténtalo de nuevo.";
export const MSG_OBJECTIVE_IMAGES = "Los catálogos de objetivos no admiten imágenes.";
export const MSG_IMPORT_NOT_SUPPORTED = "Crear un catálogo desde un archivo solo está disponible para catálogos normales.";

// Nombre amigable de un tipo requerido (Texto, Fecha, Decimal) para los mensajes. Un tipo desconocido se muestra tal cual.
const REQUIRED_TYPE_NAMES: Record<string, string> = { STRING: "Texto", DATE: "Fecha", NUMERIC: "Decimal" };

export const requiredTypeName = (type: string): string => REQUIRED_TYPE_NAMES[type.toUpperCase()] ?? type;

export type ObjectiveOperation = "delete" | "type-change" | "generic";

// Mensaje de OBJECTIVE_REQUIRED_FIELD armado con `required_type` (no con el texto del servidor).
export function objectiveRequiredMessage(requiredType: string | null, operation: ObjectiveOperation = "generic"): string {
  if (!requiredType) {
    return "Esta operación deja al catálogo de objetivos sin un campo mínimo requerido.";
  }

  const name = requiredTypeName(requiredType);

  if (operation === "delete") {
    return `Este campo no se puede eliminar porque es el único campo ${name} requerido por el catálogo de objetivos.`;
  }

  if (operation === "type-change") {
    return `No se puede cambiar el tipo de este campo porque es el único campo ${name} requerido por el catálogo de objetivos.`;
  }

  return `Esta operación no se puede completar porque deja al catálogo de objetivos sin su único campo ${name} requerido.`;
}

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
  // Integridad de objetivos (ver arriba).
  required_type?: string;
  missing_types?: string[];
}

export type StructureFailure =
  // Otra operacion de estructura (alta, lote, reorden, PUT de orden) modifico o esta modificando los campos: se recarga y se pide revisar. Nunca se reintenta solo.
  | { kind: "structure-conflict"; message: string }
  // La pantalla trabajaba sobre un orden anterior (`expected` ya no coincide).
  | { kind: "order-conflict"; message: string }
  // El catalogo no tiene fila de control (estado de reparacion): no se hizo nada.
  | { kind: "control-missing"; message: string }
  // Catalogo de OBJETIVOS: la operacion dejaria sin el ultimo campo requerido de un tipo (STRING / DATE / NUMERIC). Es una regla funcional, no un conflicto de infraestructura.
  | { kind: "objective-required"; requiredType: string | null; campoId?: string; message: string }
  // Catalogo de OBJETIVOS incompleto: no se puede crear ni actualizar la tabla todavia. Es una condicion de configuracion, no un error del sistema.
  | { kind: "objective-unmet"; missingTypes: string[]; message: string }
  // Tipo de catalogo invalido o imagenes en un catalogo de objetivos: no deberian ocurrir desde la interfaz; se muestran como error general.
  | { kind: "catalog-type"; code: string; message: string }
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

  for (const key of ["client_id", "field", "campo_id", "required_type"] as const) {
    if (typeof item[key] === "string") {
      issue[key] = item[key] as string;
    }
  }

  if (Array.isArray(item.missing_types)) {
    issue.missing_types = item.missing_types.filter((type): type is string => typeof type === "string");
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
export function parseStructureFailure(status: number | undefined, body: unknown, operation: ObjectiveOperation = "generic"): StructureFailure {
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

  const required = issues.find((item) => item.code === CODE_OBJECTIVE_REQUIRED_FIELD);

  if (required) {
    const requiredType = required.required_type ?? null;

    return { kind: "objective-required", requiredType, ...(required.campo_id ? { campoId: required.campo_id } : {}), message: requiredType ? objectiveRequiredMessage(requiredType, operation) : required.message };
  }

  const unmet = issues.find((item) => item.code === CODE_OBJECTIVE_REQUIREMENTS_UNMET);

  if (unmet) {
    return { kind: "objective-unmet", missingTypes: unmet.missing_types ?? [], message: MSG_OBJECTIVE_UNMET };
  }

  const typeIssue = issues.find((item) => item.code === CODE_CATALOG_TYPE_INVALID || item.code === CODE_OBJECTIVE_IMAGES_NOT_ALLOWED || item.code === CODE_CATALOG_TYPE_IMPORT_NOT_SUPPORTED);

  if (typeIssue) {
    const messages: Record<string, string> = {
      [CODE_CATALOG_TYPE_INVALID]: MSG_CATALOG_TYPE_INVALID,
      [CODE_OBJECTIVE_IMAGES_NOT_ALLOWED]: MSG_OBJECTIVE_IMAGES,
      [CODE_CATALOG_TYPE_IMPORT_NOT_SUPPORTED]: MSG_IMPORT_NOT_SUPPORTED,
    };

    return { kind: "catalog-type", code: typeIssue.code, message: messages[typeIssue.code] };
  }

  if (issues.length > 0) {
    return { kind: "issues", issues, message: issues[0].message };
  }

  return { kind: "global", message: detailMessage(detail), status };
}
