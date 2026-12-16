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
  | "MANAGE_CATALOG" // crear/desactivar/reactivar catalogos, crear la tabla, solicitar borrado, metadata de la organizacion
  | "VIEW_HISTORY"; // versiones anteriores de un historico (consultar y exportar); el estado actual y las bajas vigentes son READ

const VIEWER_CAPABILITIES: readonly Capability[] = ["READ", "EXPORT"];
const EDITOR_CAPABILITIES: readonly Capability[] = [...VIEWER_CAPABILITIES, "WRITE_RECORDS", "IMPORT_RECORDS", "UPLOAD_IMAGE"];
const ADMIN_CAPABILITIES: readonly Capability[] = [...EDITOR_CAPABILITIES, "IMPORT_FILE", "MANAGE_FIELDS", "MANAGE_CATALOG", "VIEW_HISTORY"];

export const ROLE_CAPABILITIES: Record<Exclude<Role, "SUPER_ADMIN">, readonly Capability[]> = {
  VIEWER: VIEWER_CAPABILITIES,
  EDITOR: EDITOR_CAPABILITIES,
  ADMIN: ADMIN_CAPABILITIES,
};

// Capacidades PROPIAS de la interfaz (no son permisos del backend): se resuelven con una capacidad real.
//   VIEW_ADMIN_METADATA        codigo y estado de la organizacion, "Permite imagenes", carpeta y rutas de imagenes... solo ADMIN y SUPER_ADMIN
//   VIEW_FIELD_CONFIGURATION   pantalla "Campos" (nombre, tipo y configuracion de cada campo): solo ADMIN y SUPER_ADMIN; VIEWER y EDITOR no entran
export type UiCapability = Capability | "VIEW_ADMIN_METADATA" | "VIEW_FIELD_CONFIGURATION";

const UI_CAPABILITY_BACKING: Record<"VIEW_ADMIN_METADATA" | "VIEW_FIELD_CONFIGURATION", Capability> = {
  VIEW_ADMIN_METADATA: "MANAGE_CATALOG",
  VIEW_FIELD_CONFIGURATION: "MANAGE_FIELDS",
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

export function can(role: Role | null, capability: UiCapability): boolean {
  if (role === null) {
    return false;
  }

  const backing: Capability = capability === "VIEW_ADMIN_METADATA" || capability === "VIEW_FIELD_CONFIGURATION" ? UI_CAPABILITY_BACKING[capability] : capability;

  return role === "SUPER_ADMIN" || ROLE_CAPABILITIES[role].includes(backing);
}

// --- Helpers semanticos: las pantallas usan estos nombres, no comparan roles ------------------------------------------------------------------

export const canEditRecords = (role: Role | null) => can(role, "WRITE_RECORDS");
export const canDeleteRecords = (role: Role | null) => can(role, "WRITE_RECORDS");        // en el backend borrar un registro es WRITE_RECORDS
export const canCreateRecords = (role: Role | null) => can(role, "WRITE_RECORDS");
export const canImportRecords = (role: Role | null) => can(role, "IMPORT_RECORDS");
export const canManageFields = (role: Role | null) => can(role, "MANAGE_FIELDS");
export const canManageCatalog = (role: Role | null) => can(role, "MANAGE_CATALOG");        // crear, desactivar y reactivar catalogos; crear la tabla
export const canViewHistory = (role: Role | null) => can(role, "VIEW_HISTORY");            // versiones anteriores de un historico
export const canViewOrganizationAdminMetadata = (role: Role | null) => can(role, "VIEW_ADMIN_METADATA");  // codigo, estado y datos administrativos de la organizacion
export const canViewCatalogAdminMetadata = (role: Role | null) => can(role, "VIEW_ADMIN_METADATA");        // "Permite imagenes", carpeta de imagenes, tabla...
export const canViewFieldConfiguration = (role: Role | null) => can(role, "VIEW_FIELD_CONFIGURATION");     // pantalla Campos

// Pantalla «Configurar organización» (docs: PUT /organizations/{id} es require_super_admin; dominios y logo se leen/escriben segun el backend con MANAGE_CATALOG o super admin).
// Cada seccion se dibuja solo si el rol puede usarla; el ADMIN conserva exactamente lo que ya podia (logo y dominios en solo lectura/segun can_manage del backend) y no ve la edicion general.
export const canEditOrganizationGeneral = (role: Role | null) => role === "SUPER_ADMIN";
export const canViewOrganizationDomains = (role: Role | null) => can(role, "VIEW_ADMIN_METADATA");
export const canManageOrganizationLogo = (role: Role | null) => can(role, "VIEW_ADMIN_METADATA");

export function organizationSettingsSections(role: Role | null): { general: boolean; domains: boolean; logo: boolean; any: boolean } {
  const general = canEditOrganizationGeneral(role);
  const domains = canViewOrganizationDomains(role);
  const logo = canManageOrganizationLogo(role);

  return { general, domains, logo, any: general || domains || logo };
}

// ¿Hay alguna accion sobre registros? Si no, la columna ACCIONES no se dibuja.
export const hasRecordActions = (role: Role | null) => canEditRecords(role) || canDeleteRecords(role);
