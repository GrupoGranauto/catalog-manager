// Estilo único de tablas (AI DS: DataTable): separador horizontal de 1 px, encabezado de 40 px en superficie alterna con texto de 12 px SemiBold en MAYÚSCULAS,
// filas de 48 px y hover sutil. Sin cuadrícula vertical (solo la variante densa la lleva). Se usa con <table className={tableClass}>; el borde exterior lo pone la
// tarjeta que contiene la tabla.

const cell = "border-b border-line px-3 py-3.5 first:pl-4 last:pr-4";

export const tableClass =
  "min-w-full border-separate border-spacing-0 text-sm";

// El fondo va en cada <th> (no en <thead>) para que la cabecera sticky sea opaca.
export const theadClass = "";

export const thClass =
  "h-10 whitespace-nowrap border-b border-line bg-table-head px-3 text-left text-xs font-semibold uppercase tracking-wide text-secondary first:pl-4 last:pr-4";

// Cabecera fija al hacer scroll dentro de un contenedor con altura máxima.
export const thStickyClass = `${thClass} sticky top-0 z-10`;

// La última fila no lleva línea inferior: ya la marca el borde de la tarjeta.
export const tbodyClass = "[&>tr:last-child>td]:border-b-0";

export const trClass = "transition-colors duration-100 hover:bg-hover";

export const tdClass = `whitespace-nowrap ${cell} text-ink`;

export const tdMutedClass = `whitespace-nowrap ${cell} text-muted`;

// Celda que puede ajustar el texto a varias líneas.
export const tdWrapClass = `${cell} text-ink`;
