// Clases de botón compartidas (AI DS: Button). Altura de control 40 px, radio 6 px, texto 14 px Medium, sin sombra (se aplican a <button> o <Link>).
const base =
  "inline-flex min-h-10 items-center justify-center gap-2 whitespace-nowrap rounded-md px-4 text-sm font-medium transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50";

// Primary: la acción principal de la zona (uno por zona de acciones).
export const btnPrimary = `${base} bg-primary text-on-primary hover:bg-primary-hover active:bg-primary-active disabled:bg-hover disabled:text-muted disabled:opacity-100`;

// Tertiary: acciones neutrales (Cancelar, Exportar): borde gris.
export const btnSecondary = `${base} border border-line-strong bg-surface text-ink hover:bg-hover`;

// Danger outline: disparador de una acción destructiva (borde + texto rojo, sin relleno).
export const btnDanger = `${base} border border-line-strong bg-surface text-danger hover:border-danger-border hover:bg-danger-soft`;

// Danger: confirmación de una acción destructiva (relleno rojo).
export const btnDangerSolid = `${base} bg-danger-solid text-white hover:bg-danger-solid-hover disabled:bg-hover disabled:text-muted disabled:opacity-100`;

// Small: 32 px, texto 13 px.
export const btnSmall = "min-h-8 px-3 text-[13px]";

// Botón cuadrado solo con icono (acciones por fila, etc.). Siempre con aria-label.
export const btnIconDanger =
  "inline-flex h-8 w-8 items-center justify-center rounded-md border border-line-strong text-danger transition-colors duration-100 hover:border-danger-border hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50";

// Acción de fila de tabla / tarjeta (32 px, texto 13 px, solo icono en pantallas angostas y icono + texto desde `lg`). Una variante por intención: primary (abrir, editar), success
// (reactivar) y danger (dar de baja). Sustituye a las cadenas de clases repetidas en cada tabla.
const rowAction =
  "inline-flex h-8 min-w-8 items-center justify-center gap-1.5 rounded-md border border-line-strong bg-surface px-2 text-[13px] font-medium transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50 lg:px-3";

export const btnRowPrimary = `${rowAction} text-primary hover:border-primary-soft-border hover:bg-primary-soft`;
export const btnRowSuccess = `${rowAction} text-success hover:border-success-border hover:bg-success-soft`;
export const btnRowDanger = `${rowAction} text-danger hover:border-danger-border hover:bg-danger-soft`;
