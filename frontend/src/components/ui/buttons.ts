// Clases de botón compartidas para el nuevo diseño (se aplican a <button> o <Link>).
const base =
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg px-4 py-2 text-sm font-semibold transition disabled:cursor-not-allowed disabled:opacity-50";

export const btnPrimary = `${base} bg-primary text-white shadow-sm hover:bg-primary-hover`;

export const btnSecondary = `${base} border border-line bg-surface text-ink hover:border-primary/40 hover:bg-primary-soft`;

// Acciones destructivas: rojo discreto (borde + texto), sin relleno.
export const btnDanger = `${base} border border-line bg-surface text-danger hover:border-danger/40 hover:bg-danger-soft`;

// Confirmación de una acción destructiva (relleno rojo).
export const btnDangerSolid = `${base} bg-danger text-white hover:opacity-90`;

export const btnSmall = "px-3 py-1.5 text-xs";

// Botón cuadrado solo con icono (acciones por fila, etc.).
export const btnIconDanger =
  "inline-flex h-8 w-8 items-center justify-center rounded-lg border border-line text-danger transition hover:border-danger/40 hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-50";
