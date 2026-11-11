// Edicion y eliminacion de UN campo: payload, resultado de la solicitud y mensajes. Modulo puro (sin React) para probarlo con `npm test`.
//
// No cambia ningun contrato del backend: `PUT /catalogs/{id}/fields/{campo_id}` y `DELETE /catalogs/{id}/fields/{campo_id}` reciben y devuelven lo mismo de siempre. Un PUT que cambia el
// `orden` toma la fila de control de estructura (~6 s) y puede responder 409 `FIELD_STRUCTURE_CONFLICT`; los demas PUT son una sentencia simple.
import { buildFormula, validateDraft, type CalculableField, type FormulaDraft } from "@/lib/calculatedFields";
import { typeToSend, type TypeLock } from "@/lib/fieldTypes";
import { MSG_REQUEST_FAILED, parseStructureFailure, type ObjectiveOperation } from "@/lib/structureErrors";

export const MSG_UPDATE_FAILED = "No se pudo actualizar el campo";
export const MSG_DELETE_FAILED = "No se pudo eliminar el campo";
export const MSG_UNEXPECTED_ERROR = "Ocurrió un error inesperado";

export interface FieldEditInput {
  isCalculated: boolean;
  etiqueta: string;
  // El orden ya NO se captura en la edicion: se administra arrastrando en la lista de campos. El PUT conserva el actual (el backend lo sigue exigiendo y no lo cambia).
  currentOrden: number;
  currentTipo: string;
  selectedTipo: string;
  obligatorio: boolean;
  typeLock: TypeLock;
  formulaChanged: boolean;
  draft: FormulaDraft;
  fields: readonly CalculableField[];
}

// Cuerpo del PUT. Calculado: etiqueta, orden y (si cambio) la formula; sin tipo (lo decide la formula) ni obligatorio. Normal: etiqueta, tipo (el actual si esta bloqueado), obligatorio y
// orden. Una formula cambiada e incompleta nunca se envia: se devuelve el problema para mostrarlo.
export function buildEditPayload(input: FieldEditInput): { payload: Record<string, unknown> } | { error: string } {
  const orden = input.currentOrden;

  if (input.isCalculated) {
    if (input.formulaChanged) {
      const problems = validateDraft(input.draft, input.fields);

      if (problems.length > 0) {
        return { error: problems[0] };
      }
    }

    return { payload: { etiqueta: input.etiqueta, orden, ...(input.formulaChanged ? { calculo: buildFormula(input.draft) } : {}) } };
  }

  return { payload: { etiqueta: input.etiqueta, tipo: typeToSend(input.typeLock, input.currentTipo, input.selectedTipo), obligatorio: input.obligatorio, orden } };
}

export interface RequestResult {
  ok: boolean;
  status?: number;
  json: () => Promise<unknown>;
}

export type EditOutcome =
  | { outcome: "saved" }
  | { outcome: "invalid"; message: string }
  // `reload`: el servidor pide recargar la pantalla (otra operacion de estructura cambio los campos); nunca se reintenta solo.
  | { outcome: "failed"; message: string; reload: boolean };

async function bodyOf(response: RequestResult): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

function failureMessage(status: number | undefined, body: unknown, fallback: string, operation: ObjectiveOperation = "generic"): { message: string; reload: boolean } {
  const failure = parseStructureFailure(status, body, operation);
  const message = failure.message === MSG_REQUEST_FAILED ? fallback : failure.message;

  return { message, reload: failure.kind === "structure-conflict" || failure.kind === "order-conflict" };
}

// Envia la edicion. No devuelve "saved" hasta que el backend confirme (`ok`).
export async function submitFieldEdit(input: FieldEditInput, put: (payload: Record<string, unknown>) => Promise<RequestResult>): Promise<EditOutcome> {
  const built = buildEditPayload(input);

  if ("error" in built) {
    return { outcome: "invalid", message: built.error };
  }

  let response: RequestResult;

  try {
    response = await put(built.payload);
  } catch (err) {
    return { outcome: "failed", message: err instanceof Error && err.message ? err.message : MSG_UNEXPECTED_ERROR, reload: false };
  }

  if (response.ok) {
    return { outcome: "saved" };
  }

  // El PUT solo toca la integridad de objetivos al cambiar el tipo: OBJECTIVE_REQUIRED_FIELD se explica como cambio de tipo.
  return { outcome: "failed", ...failureMessage(response.status, await bodyOf(response), MSG_UPDATE_FAILED, "type-change") };
}

export type DeleteOutcome = { outcome: "deleted" } | { outcome: "failed"; message: string };

// Envia la eliminacion. No devuelve "deleted" hasta que el backend confirme; un 409 (ultimo campo de imagen, campo de nombre de imagen, dependencias calculadas...) trae su mensaje real.
export async function submitFieldDelete(remove: () => Promise<RequestResult>): Promise<DeleteOutcome> {
  let response: RequestResult;

  try {
    response = await remove();
  } catch (err) {
    return { outcome: "failed", message: err instanceof Error && err.message ? err.message : MSG_UNEXPECTED_ERROR };
  }

  if (response.ok) {
    return { outcome: "deleted" };
  }

  // Un 409 del backend trae su motivo: dependencias calculadas, imagenes u OBJECTIVE_REQUIRED_FIELD (se explica con `required_type`, no con el texto del servidor).
  const failure = parseStructureFailure(response.status, await bodyOf(response), "delete");

  return { outcome: "failed", message: failure.message === MSG_REQUEST_FAILED ? MSG_DELETE_FAILED : failure.message };
}
