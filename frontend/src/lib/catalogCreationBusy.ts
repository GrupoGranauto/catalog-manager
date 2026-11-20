// CATALOG-CREATION-BUSY-UX: contencion temporal al crear un catalogo.
//
// El backend responde 409 con `detail = { code: "CATALOG_CREATION_BUSY", message }` cuando otra operacion sobre la identidad de los catalogos estaba en curso y la peticion no logro
// completarse dentro de sus reintentos internos. NO significa que ya exista un catalogo con ese nombre o esa tabla: esos casos tienen sus propios codigos (CATALOG_NAME_EXISTS,
// CATALOG_TABLE_EXISTS, CATALOG_PHYSICAL_TABLE_TAKEN) y se siguen mostrando con el mensaje del backend. Aqui solo se reconoce el codigo estable (nunca el texto del mensaje).
//
// Sin reintento automatico: el backend ya tiene su propia politica de reintentos; otra capa en el navegador aumentaria la contencion. El usuario decide cuando volver a intentar.

export const CODE_CATALOG_CREATION_BUSY = "CATALOG_CREATION_BUSY";

export const MSG_CREATION_BUSY_TITLE = "No se pudo crear el catálogo en este momento";
export const MSG_CREATION_BUSY_BODY = "Otra operación está procesando este catálogo. Revisa si ya fue creado y, si no aparece, vuelve a intentarlo.";
export const MSG_CREATION_BUSY_RETRY = "Volver a intentar";
export const MSG_CREATION_BUSY_REVIEW = "Revisar catálogos";

// true solo para el 409 con el codigo estable de contencion. Cualquier otro 409 (nombre, tabla, tabla fisica ocupada, dataset) y cualquier 5xx NO lo es.
export function isCatalogCreationBusy(status: number, body: unknown): boolean {
  if (status !== 409 || typeof body !== "object" || body === null) {
    return false;
  }

  const detail = (body as { detail?: unknown }).detail;

  return typeof detail === "object" && detail !== null && (detail as { code?: unknown }).code === CODE_CATALOG_CREATION_BUSY;
}

// Contador del aviso tras cada intento: un nuevo BUSY lo incrementa (el aviso se vuelve a montar y a anunciar); cualquier otro desenlace (exito, NAME/TABLE/K3, dataset, 5xx) lo apaga.
export function nextBusyAttempt(previous: number, busyOutcome: boolean): number {
  return busyOutcome ? previous + 1 : 0;
}

// Ruta de la lista de catalogos de la organizacion (donde se verifica si la creacion llego a completarse).
export function catalogListPath(organizationId: string): string {
  return `/organizations/${encodeURIComponent(organizationId)}`;
}
