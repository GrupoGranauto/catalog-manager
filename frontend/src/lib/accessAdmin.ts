// Administracion global de accesos (/accesos): tipos y reglas de presentacion. Modulo puro (sin React ni Firebase) para probarlo con `npm test`.
//
// La AUTORIZACION vive en el backend (/access): aqui solo se evita enviar peticiones que el backend rechazaria y se explican los errores. No hay una
// segunda matriz de permisos: que organizaciones y catalogos se ofrecen lo decide lo que el backend devuelve en /access/options.

export const ASSIGNABLE_ROLES = ["VIEWER", "EDITOR", "ADMIN"] as const;
export type AssignableRole = (typeof ASSIGNABLE_ROLES)[number];

export const SCOPED_ROLES: readonly string[] = ["VIEWER", "EDITOR"];

export const ESTADOS = [
  { value: "activo", label: "Activos" },
  { value: "inactivo", label: "Inactivos" },
  { value: "sin_organizacion", label: "Sin organización" },
] as const;

export const DEBOUNCE_MS = 300;
export const PAGE_SIZE = 25;

export const MSG_LAST_ADMIN = "La organización debe conservar al menos un administrador.";
export const MSG_NO_CATALOGS = "Sin catálogos asignados";

export interface AccessCatalog {
  catalogo_id: string;
  nombre: string;
}

export interface AccessAssignment {
  usuario_organizacion_id: string;
  organizacion_id: string;
  organizacion_nombre: string;
  rol: string;
  all_catalogs: boolean;
  catalogs: AccessCatalog[];
  catalog_count: number;
  effective: boolean;
}

export interface AccessUser {
  usuario_id: string;
  email: string;
  nombre: string;
  activo: boolean;
  pendiente: boolean;
  sin_organizacion: boolean;
  assignments: AccessAssignment[];
}

export interface AccessUsersResponse {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  data: AccessUser[];
}

export interface AccessOrganization {
  organizacion_id: string;
  nombre: string;
  codigo: string;
  catalogs: AccessCatalog[];
}

export interface AccessOptions {
  roles: string[];
  can_manage_all: boolean;
  organizations: AccessOrganization[];
}

export interface UsersQuery {
  search?: string;
  organizationId?: string;
  rol?: string;
  estado?: string;
  page?: number;
  pageSize?: number;
}

// Solo viajan los filtros con valor (nada de `search=&rol=`): el backend valida y acota cada uno.
export function buildUsersQuery(query: UsersQuery): string {
  const params = new URLSearchParams();
  const search = (query.search ?? "").trim();

  if (search) params.set("search", search.slice(0, 100));
  if (query.organizationId) params.set("organization_id", query.organizationId);
  if (query.rol) params.set("rol", query.rol);
  if (query.estado) params.set("estado", query.estado);
  if (query.page && query.page > 1) params.set("page", String(query.page));
  params.set("page_size", String(query.pageSize ?? PAGE_SIZE));

  return params.toString();
}

export function needsCatalogs(rol: string): boolean {
  return SCOPED_ROLES.includes(rol);
}

export function toggleId(ids: readonly string[], id: string): string[] {
  return ids.includes(id) ? ids.filter((item) => item !== id) : [...ids, id];
}

// VIEWER/EDITOR: al menos un catalogo de la organizacion elegida; ADMIN: ninguno (ya tiene todos).
export function validateGrant(input: { rol: string; catalogIds: readonly string[] }): string | null {
  if (!(ASSIGNABLE_ROLES as readonly string[]).includes(input.rol)) {
    return "Elige un rol.";
  }

  if (needsCatalogs(input.rol) && input.catalogIds.length === 0) {
    return "Selecciona al menos un catálogo para un VIEWER o EDITOR.";
  }

  if (!needsCatalogs(input.rol) && input.catalogIds.length > 0) {
    return "Un ADMIN tiene todos los catálogos de su organización.";
  }

  return null;
}

// ADMIN -> VIEWER/EDITOR no hereda "todos": hay que elegir al menos un catalogo. Cualquier otro cambio no pide catalogos.
export function validateRoleChange(input: { from: string; to: string; catalogIds: readonly string[] }): string | null {
  if (!(ASSIGNABLE_ROLES as readonly string[]).includes(input.to)) {
    return "Elige un rol.";
  }

  if (input.from === input.to) {
    return "Elige un rol distinto al actual.";
  }

  if (input.from === "ADMIN" && needsCatalogs(input.to) && input.catalogIds.length === 0) {
    return "Al pasar de ADMIN a VIEWER o EDITOR debes elegir al menos un catálogo.";
  }

  return null;
}

// El selector de catalogos solo aparece en el unico cambio que lo necesita.
export function roleChangeNeedsCatalogs(from: string, to: string): boolean {
  return from === "ADMIN" && needsCatalogs(to);
}

export function catalogSummary(assignment: Pick<AccessAssignment, "all_catalogs" | "catalogs" | "catalog_count">): string {
  if (assignment.all_catalogs) {
    return "Todos";
  }

  if (assignment.catalog_count === 0) {
    return MSG_NO_CATALOGS;
  }

  if (assignment.catalog_count <= 2) {
    return assignment.catalogs.map((catalog) => catalog.nombre).join(", ");
  }

  return `${assignment.catalog_count} asignados`;
}

export interface ApiErrorInfo {
  code: string | null;
  message: string;
  requiresConfirmation: boolean;
}

// El backend responde detail como texto (errores antiguos / validacion) o como {code, message, ...}.
export function parseApiError(status: number, body: unknown, fallback: string): ApiErrorInfo {
  const detail = typeof body === "object" && body !== null ? (body as { detail?: unknown }).detail : undefined;

  if (typeof detail === "string") {
    return { code: null, message: detail, requiresConfirmation: false };
  }

  if (Array.isArray(detail)) {
    return { code: "VALIDATION", message: "Los datos enviados no son válidos.", requiresConfirmation: false };
  }

  if (typeof detail === "object" && detail !== null) {
    const { code, message, requires_confirmation: confirm } = detail as {
      code?: unknown;
      message?: unknown;
      requires_confirmation?: unknown;
    };

    return {
      code: typeof code === "string" ? code : null,
      message: typeof message === "string" && message ? message : fallback,
      requiresConfirmation: confirm === true,
    };
  }

  return { code: null, message: status >= 500 ? "Ocurrió un error inesperado. Intenta de nuevo." : fallback, requiresConfirmation: false };
}

// Pista de menu: la autorizacion real la decide el backend en cada peticion a /access.
export function canSeeAccessMenu(appUser: { can_manage_access?: boolean } | null | undefined): boolean {
  return appUser?.can_manage_access === true;
}

export function initials(user: Pick<AccessUser, "nombre" | "email">): string {
  return (user.nombre || user.email || "?").charAt(0).toUpperCase();
}
