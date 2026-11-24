// Estilo único de tablas (AI DS: DataTable): separador horizontal de 1 px, encabezado de 40 px en superficie alterna con texto de 12 px SemiBold en MAYÚSCULAS, filas de 48 px y hover
// sutil. Sin cuadrícula vertical. Se usa con <table className={tableClass}>; el borde exterior lo pone la tarjeta que contiene la tabla. Las medidas salen de tokens (`--ai-table-*`,
// `--ai-row-*`); la variante COMPACTA (opt-in: 36 px, 13 px) se pide con los `*Compact*`. Los números van a la derecha con cifras tabulares (`numClass`, ver `lib/tableAlign`).

const cell = "border-b border-line px-3 py-2 first:pl-4 last:pr-4";

export const tableClass =
  "min-w-full border-separate border-spacing-0 text-sm";

// Variante densa (opt-in): filas de 36 px y texto de 13 px.
export const tableCompactClass =
  "min-w-full border-separate border-spacing-0 text-[13px] leading-[18px]";

// El fondo va en cada <th> (no en <thead>) para que la cabecera sticky sea opaca.
export const theadClass = "";

export const thClass =
  "h-(--ai-table-header-height) whitespace-nowrap border-b border-line bg-table-head px-3 text-left text-xs font-semibold uppercase tracking-wide text-secondary first:pl-4 last:pr-4";

export const thCompactClass = thClass.replace("h-(--ai-table-header-height)", "h-(--ai-table-header-height-compact)");

// Cabecera fija al hacer scroll dentro de un contenedor con altura máxima.
export const thStickyClass = `${thClass} sticky top-0 z-10`;

// La última fila no lleva línea inferior: ya la marca el borde de la tarjeta.
export const tbodyClass = "[&>tr:last-child>td]:border-b-0";

export const trClass = "transition-colors duration-100 hover:bg-hover";

export const tdClass = `h-(--ai-row-default) whitespace-nowrap ${cell} text-ink`;

export const tdMutedClass = `h-(--ai-row-default) whitespace-nowrap ${cell} text-muted`;

// Celda que puede ajustar el texto a varias líneas.
export const tdWrapClass = `h-(--ai-row-default) ${cell} text-ink`;

// Variante compacta de las celdas.
export const tdCompactClass = tdClass.replace("h-(--ai-row-default)", "h-(--ai-row-compact)");

// Columna numérica (montos, cantidades): a la derecha y con cifras tabulares. Se suma a la clase de la celda o del encabezado.
export const numClass = "text-right tabular-nums";

// Prioridad de columnas (AI DS: 768–1023 px oculta las de prioridad baja; < 768 px la fila pasa a tarjeta): las columnas de baja prioridad solo se muestran desde `lg`, las medias desde `md`.
export const priorityLowClass = "hidden lg:table-cell";
export const priorityMediumClass = "hidden md:table-cell";
