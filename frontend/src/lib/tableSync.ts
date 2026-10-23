// Bloqueo de salida de la pantalla Campos mientras la tabla fisica este pendiente. Modulo puro (sin React) para probarlo con `npm test`.
//
// La fuente de verdad es el BACKEND (GET /catalogs/{id}/table-status): `pending` = la tabla no existe y hay campos, o la definicion actual tiene columnas que la tabla fisica aun
// no tiene (exactamente lo que "Crear/Actualizar tabla" resuelve). El estado del cliente solo reacciona de inmediato tras un cambio; al recargar la pagina se vuelve a leer del
// backend, asi que el bloqueo sobrevive a un refresh.
//
// Limite conocido: un cambio de etiqueta, orden, obligatoriedad o tipo NO modifica la tabla fisica (solo se agregan columnas), por lo que no la deja pendiente.

export interface TypeMismatch {
  field: string;
  expected: string;
  actual: string;
}

export interface TableSyncStatus {
  exists: boolean;
  synchronized: boolean;
  pending: boolean;
  // Columnas de la definicion que la tabla fisica aun no tiene (las resuelve "Crear/Actualizar tabla").
  missing_columns: string[];
  // Campos cuya columna fisica existe con OTRO tipo (no los resuelve "Actualizar tabla": el campo debe volver al tipo de su columna).
  type_mismatches: TypeMismatch[];
  // Campos que ya tienen columna fisica: su tipo ya no se puede cambiar.
  physical_fields: string[];
}

// El catalogo cambio su estructura o su tabla fisica: quien muestra el estado vuelve a leerlo del backend.
export const TABLE_CHANGED_EVENT = "catalog-table-changed";

export const MSG_PENDING_TITLE = "Cambios pendientes en la tabla";
export const MSG_PENDING_CREATE = "Tabla pendiente de creación. Crea la tabla antes de salir de esta sección.";
export const MSG_PENDING_UPDATE = "La estructura de campos cambió y todavía no se ha aplicado a la tabla física. Actualiza la tabla antes de salir de esta sección.";
export const MSG_SYNCED = "Tabla actualizada";
export const MSG_DIALOG_TITLE = "Cambios pendientes";
export const MSG_DIALOG_BODY = "Debes crear o actualizar la tabla física antes de salir de Campos.";
export const LABEL_DIALOG_BACK = "Volver a Campos";

export function parseTableSyncStatus(body: unknown): TableSyncStatus | null {
  if (typeof body !== "object" || body === null) {
    return null;
  }

  const { exists, synchronized, pending, missing_columns: missing, type_mismatches: mismatches, physical_fields: physical } = body as Record<string, unknown>;

  if (typeof exists !== "boolean" || typeof synchronized !== "boolean" || typeof pending !== "boolean") {
    return null;
  }

  const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : []);

  return {
    exists,
    synchronized,
    pending,
    missing_columns: strings(missing),
    type_mismatches: Array.isArray(mismatches)
      ? mismatches.flatMap((item) => {
          const { field, expected, actual } = (item ?? {}) as Record<string, unknown>;

          return typeof field === "string" && typeof expected === "string" && typeof actual === "string" ? [{ field, expected, actual }] : [];
        })
      : [],
    physical_fields: strings(physical),
  };
}

// Solo el estado leido del backend decide. Sin lectura (cargando, sin permiso, error de red): no se bloquea.
export function isPending(status: TableSyncStatus | null | undefined): boolean {
  return status?.pending === true;
}

export function ctaLabel(status: TableSyncStatus): string {
  return status.exists ? "Actualizar tabla" : "Crear tabla";
}

export const MSG_PENDING_TYPES = "Hay campos cuyo tipo no coincide con su columna física. Vuelve a editar esos campos con un tipo compatible con la columna (el tipo no puede modificarse después de crear la tabla física).";

export function pendingMessage(status: TableSyncStatus): string {
  // Si solo hay tipos desalineados, "Actualizar tabla" no los resuelve: se explica que hay que corregir los campos.
  return status.exists && status.missing_columns.length === 0 && status.type_mismatches.length > 0 ? MSG_PENDING_TYPES : status.exists ? MSG_PENDING_UPDATE : MSG_PENDING_CREATE;
}

// Ruta base de la seccion Campos de un catalogo.
export function fieldsSectionPath(organizationId: string, catalogId: string): string {
  return `/organizations/${organizationId}/catalogs/${catalogId}/fields`;
}

// ¿La ruta esta dentro de Campos (la lista y sus formularios nuevo/editar)? Es la unica zona a la que se puede navegar con la tabla pendiente.
export function isInsideFieldsSection(pathname: string, organizationId: string, catalogId: string): boolean {
  const base = fieldsSectionPath(organizationId, catalogId);
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;

  return path === base || path.startsWith(`${base}/`);
}

export interface NavigationAttempt {
  pending: boolean;
  organizationId: string;
  catalogId: string;
  currentPath: string;
  // Destino absoluto o relativo (el href del enlace) y el origen actual.
  target: string;
  origin: string;
}

// ¿Hay que impedir esta navegacion interna? Si: tabla pendiente, mismo origen y destino fuera de Campos. Un destino de otro origen no es navegacion interna: lo cubre
// `beforeunload`. Un cambio solo de ancla (#...) dentro de la misma pagina no sale de Campos.
export function shouldBlockNavigation(attempt: NavigationAttempt): boolean {
  if (!attempt.pending) {
    return false;
  }

  let url: URL;

  try {
    url = new URL(attempt.target, `${attempt.origin}${attempt.currentPath}`);
  } catch {
    return false;
  }

  if (url.origin !== attempt.origin) {
    return false;
  }

  return !isInsideFieldsSection(url.pathname, attempt.organizationId, attempt.catalogId);
}

// `beforeunload` (refrescar, cerrar la pestana, ir a otro sitio) solo se registra mientras haya estructura pendiente.
export function needsBeforeUnload(status: TableSyncStatus | null | undefined): boolean {
  return isPending(status);
}

// Un clic que realmente navega en esta pestana (boton principal, sin teclas modificadoras, sin target ni download).
export function isPlainNavigationClick(event: { button: number; metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean }, anchor: { target: string; hasDownload: boolean }): boolean {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && (anchor.target === "" || anchor.target === "_self") && !anchor.hasDownload;
}
