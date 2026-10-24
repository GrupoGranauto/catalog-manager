// Colores del icono (avatar) de una organización: fondo y letras. Módulo puro (sin React) para probarlo con `npm test`.
//
// Espejo de backend/app/utils/org_colors.py: formato único #RRGGBB; un valor ausente, null, vacío o inválido usa el predeterminado (las organizaciones antiguas no se rompen).
// Los colores pertenecen a la organización y se respetan igual en tema claro y oscuro.

export const DEFAULT_ICON_BACKGROUND = "#EEEDF7";
export const DEFAULT_ICON_TEXT = "#4F46A5";

export interface OrganizationColors {
  color_icono_fondo?: string | null;
  color_icono_texto?: string | null;
}

const HEX = /^#[0-9A-Fa-f]{6}$/;

export function isValidHex(value: unknown): value is string {
  return typeof value === "string" && HEX.test(value);
}

// `#c3002f` -> `#C3002F`; null si no es exactamente #RRGGBB.
export function normalizeHex(value: unknown): string | null {
  return isValidHex(value) ? value.toUpperCase() : null;
}

export function resolveIconColors(organization: OrganizationColors | null | undefined): { background: string; text: string } {
  return {
    background: normalizeHex(organization?.color_icono_fondo) ?? DEFAULT_ICON_BACKGROUND,
    text: normalizeHex(organization?.color_icono_texto) ?? DEFAULT_ICON_TEXT,
  };
}
