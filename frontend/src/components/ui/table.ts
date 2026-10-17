// Estilo único de tablas: líneas de 1 px en gris suave, separadores verticales
// entre columnas (excepto en la última), cabecera clara y hover sutil.
// Se usa con <table className={tableClass}>; el borde exterior lo pone la
// tarjeta que contiene la tabla.

const cell =
  "border-b border-r border-zinc-200 px-4 py-2.5 last:border-r-0";

export const tableClass =
  "min-w-full border-separate border-spacing-0 text-sm";

// El fondo va en cada <th> (no en <thead>) para que la cabecera sticky sea opaca.
export const theadClass = "";

export const thClass =
  "whitespace-nowrap border-b border-r border-zinc-200 bg-table-head px-4 py-2.5 text-left text-xs font-semibold uppercase tracking-wide text-ink/70 last:border-r-0";

// Cabecera fija al hacer scroll dentro de un contenedor con altura máxima.
export const thStickyClass = `${thClass} sticky top-0 z-10`;

// La última fila no lleva línea inferior: ya la marca el borde de la tarjeta.
export const tbodyClass = "[&>tr:last-child>td]:border-b-0";

export const trClass = "transition hover:bg-primary-soft/30";

export const tdClass = `whitespace-nowrap ${cell} text-ink`;

export const tdMutedClass = `whitespace-nowrap ${cell} text-muted`;

// Celda que puede ajustar el texto a varias líneas.
export const tdWrapClass = `${cell} text-ink`;
