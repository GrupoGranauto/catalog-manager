// Permisos de la INTERFAZ: que controles se dibujan segun el rol efectivo del usuario en la organizacion. Modulo puro (sin React) para probarlo con `npm test`.
//
// Ocultar un boton NO es autorizacion: el backend decide cada peticion (backend/app/utils/authorization.py, ROLE_PERMISSIONS) y la interfaz solo evita ofrecer lo que el backend rechazaria.
// Esta tabla refleja esa matriz y NO la amplia: si cambia en el backend, cambia aqui (hay una prueba que compara ambas).
//
// El rol sale de la sesion que devuelve el backend (`/auth/me`): `is_super_admin` y `roles` por organizacion. Nunca se infiere del correo, del dominio ni de la ruta.

export type Role = "VIEWER" | "EDITOR" | "ADMIN" | "SUPER_ADMIN";

export type Capability =
  | "READ"
  | "EXPORT"
  | "WRITE_RECORDS" // crear, editar y borrar registros
  | "IMPORT_RECORDS"
  | "UPLOAD_IMAGE"
  | "IMPORT_FILE"
  | "MANAGE_FIELDS"
  | "MANAGE_CATALOG"; // crear/desactivar/reactivar catalogos, crear la tabla, solicitar borrado, metadata de la organizacion

const VIEWER_CAPABILITIES: readonly Capability[] = ["READ", "EXPORT"];
const EDITOR_CAPABILITIES: readonly Capability[] = [...VIEWER_CAPABILITIES, "WRITE_RECORDS", "IMPORT_RECORDS", "UPLOAD_IMAGE"];
const ADMIN_CAPABILITIES: readonly Capability[] = [...EDITOR_CAPABILITIES, "IMPORT_FILE", "MANAGE_FIELDS", "MANAGE_CATALOG"];

export const ROLE_CAPABILITIES: Record<Exclude<Role, "SUPER_ADMIN">, readonly Capability[]> = {
  VIEWER: VIEWER_CAPABILITIES,
  EDITOR: EDITOR_CAPABILITIES,
  ADMIN: ADMIN_CAPABILITIES,
};

export interface SessionUser {
  is_super_admin?: boolean;
  roles?: { organizacion_id: string; rol: string }[];
}

// Rol efectivo en esa organizacion (el de mas permisos si hubiera varios, igual que el backend). null = sin rol: no se muestra nada.
export function effectiveRole(user: SessionUser | null | undefined, organizationId: string | null | undefined): Role | null {
  if (!user) {
    return null;
  }

  if (user.is_super_admin === true) {
    return "SUPER_ADMIN";
  }

  let best: Exclude<Role, "SUPER_ADMIN"> | null = null;

  for (const assignment of user.roles ?? []) {
    const role = String(assignment.rol).toUpperCase();

    if (assignment.organizacion_id !== organizationId || !(role in ROLE_CAPABILITIES)) {
      continue;
    }

    const known = role as Exclude<Role, "SUPER_ADMIN">;

    if (best === null || ROLE_CAPABILITIES[known].length > ROLE_CAPABILITIES[best].length) {
      best = known;
    }
  }

  return best;
}

export function can(role: Role | null, capability: Capability): boolean {
  if (role === null) {
    return false;
  }

  return role === "SUPER_ADMIN" || ROLE_CAPABILITIES[role].includes(capability);
}

// --- Helpers semanticos: las pantallas usan estos nombres, no comparan roles ------------------------------------------------------------------

export const canEditRecords = (role: Role | null) => can(role, "WRITE_RECORDS");
export const canDeleteRecords = (role: Role | null) => can(role, "WRITE_RECORDS");        // en el backend borrar un registro es WRITE_RECORDS
export const canCreateRecords = (role: Role | null) => can(role, "WRITE_RECORDS");
export const canImportRecords = (role: Role | null) => can(role, "IMPORT_RECORDS");
export const canManageFields = (role: Role | null) => can(role, "MANAGE_FIELDS");
export const canManageCatalog = (role: Role | null) => can(role, "MANAGE_CATALOG");        // crear, desactivar y reactivar catalogos; crear la tabla
export const canViewOrganizationAdminMetadata = (role: Role | null) => can(role, "MANAGE_CATALOG");  // codigo y datos administrativos de la organizacion

// ¿Hay alguna accion sobre registros? Si no, la columna ACCIONES no se dibuja.
export const hasRecordActions = (role: Role | null) => canEditRecords(role) || canDeleteRecords(role);
