// Dominios de correo de una organizacion (docs/dominios-organizacion.md). Modulo puro (sin React) para probarlo con `npm test`.
//
// REGLA: un dominio permitido NUNCA concede acceso a Catalog Manager; solo hace elegible a un correo. Aqui solo se repite el formato del backend
// (backend/app/services/email_domains.py) para avisar antes de enviar; la fuente de verdad es el backend. Mismos casos de prueba en ambos lados.
//
// La interfaz NO decide por rol: los controles de edicion dependen de `can_manage` que responde el backend.

export interface OrganizationDomain {
  domain_id: string;
  dominio: string;
  activo: boolean;
  principal: boolean;
}

export interface OrganizationDomainsResponse {
  total: number;
  data: OrganizationDomain[];
  can_manage: boolean;
}

const DOMAIN_PATTERN = /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;

export const MSG_INVALID_DOMAIN =
  "El dominio no es válido. Usa un dominio como empresa.mx (sin @, sin https:// y sin rutas).";

// trim + minusculas + sin `@` inicial (igual que normalize_email_domain del backend).
export function normalizeEmailDomain(value: string | null | undefined): string {
  const text = (value ?? "").trim().toLowerCase();

  return text.startsWith("@") ? text.slice(1) : text;
}

export function isValidEmailDomain(value: string | null | undefined): boolean {
  return DOMAIN_PATTERN.test(normalizeEmailDomain(value));
}

// Mensaje de error para el texto escrito (null si es valido o esta vacio: vacio solo bloquea el envio).
export function domainError(value: string): string | null {
  if (normalizeEmailDomain(value) === "") {
    return null;
  }

  return isValidEmailDomain(value) ? null : MSG_INVALID_DOMAIN;
}

export function displayDomain(domain: string): string {
  return `@${domain}`;
}

// Lo que se puede hacer con un dominio segun su estado (los controles solo existen si el backend permite administrar).
export function domainActions(domain: Pick<OrganizationDomain, "activo" | "principal">): string[] {
  if (!domain.activo) {
    return ["edit", "enable"];
  }

  return domain.principal ? ["edit", "disable"] : ["edit", "make-primary", "disable"];
}
