// Aprobacion del borrado definitivo de un catalogo (SUPER_ADMIN). Modulo puro (sin React) para probarlo con `npm test`.
//
// A-28: si se pide borrar la tabla fisica y esa tabla NO existe (nunca se creo, o ya se borro) y no hay constancia de un borrado previo, el backend responde 409 y NO sigue:
// el SUPER_ADMIN debe confirmar expresamente (`acknowledge_missing_table: true`) que quiere continuar solo con la metadata. La interfaz reacciona UNICAMENTE a ese 409
// concreto; cualquier otro 409 (catalogo activo, tabla de otro catalogo, borrado en curso...) se muestra como el error que es.
//
// El backend responde ese 409 con un `detail` de texto (sin codigo). El texto vive en backend/app/services/catalog_service.py (MSG_TABLE_MISSING) y hay una prueba que
// comprueba que este prefijo sigue siendo el de ese mensaje: si cambia, la prueba falla en lugar de romper la confirmacion en silencio.

export const MISSING_TABLE_DETAIL_PREFIX = "La tabla fisica de este catalogo ya no existe y no hay constancia de una eliminacion previa";

export const MISSING_TABLE_TITLE = "La tabla física no existe";
export const MISSING_TABLE_DESCRIPTION =
  "La tabla de BigQuery asociada a este catálogo ya no existe o nunca fue creada. Puedes continuar eliminando únicamente la metadata del catálogo. Esta acción no eliminará ninguna tabla física.";
export const MISSING_TABLE_CONFIRM_LABEL = "Continuar y eliminar metadata";

export const TABLE_MISSING_WARNING_TITLE = "La tabla física no existe.";
export const TABLE_MISSING_WARNING_BODY = "Si continúas, solo se eliminará la metadata del catálogo.";

// ¿Es el 409 de "tabla fisica faltante sin confirmar"? Solo ese: status 409 Y el mensaje especifico.
export function isMissingTableConflict(status: number, body: unknown): boolean {
  if (status !== 409 || typeof body !== "object" || body === null) {
    return false;
  }

  const detail = (body as { detail?: unknown }).detail;

  return typeof detail === "string" && detail.startsWith(MISSING_TABLE_DETAIL_PREFIX);
}

// Cuerpo de la aprobacion. `acknowledge_missing_table` solo viaja cuando el SUPER_ADMIN lo confirmo.
export function buildApprovalBody(deletePhysicalTable: boolean, acknowledgeMissingTable = false): Record<string, boolean> {
  return acknowledgeMissingTable
    ? { delete_physical_table: deletePhysicalTable, acknowledge_missing_table: true }
    : { delete_physical_table: deletePhysicalTable };
}

// `exists` de GET /catalogs/{id}/table-status, o null si no se pudo saber (la comprobacion previa es una ayuda: el manejo del 409 sigue siendo obligatorio).
export function tableExistsFrom(body: unknown): boolean | null {
  if (typeof body !== "object" || body === null) {
    return null;
  }

  const exists = (body as { exists?: unknown }).exists;

  return typeof exists === "boolean" ? exists : null;
}
