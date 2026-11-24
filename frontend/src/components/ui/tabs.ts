// Estilo único de pestañas (AI DS Tabs): 44 px de alto, gap de 24 px, texto de 14 px Medium, línea base de 1 px y, en la activa, indicador inferior de 2 px `primary`. Lo comparten SubNav
// (enlaces de ruta) y OrganizationTabs (pestañas de estado): cambia la semántica, no la apariencia. Sin íconos, sin fondos ni píldoras; en < 768 px se desplazan en horizontal sin partir
// las etiquetas. El foco (anillo global de :focus-visible) va hacia adentro para que el contenedor con scroll no lo recorte.

// Contenedor con scroll horizontal (angosto) que sangra al borde de la página en móvil.
export const tabsScrollClass = "-mx-4 overflow-x-auto overflow-y-hidden px-4 [scrollbar-width:none] sm:mx-0 sm:px-0";

// Fila de pestañas con la línea base del conjunto.
export const tabsRowClass = "flex min-w-max gap-6 border-b border-line";

const tabBase =
  "-mb-px inline-flex h-11 shrink-0 items-center whitespace-nowrap border-b-2 text-sm font-medium transition-colors duration-100 focus-visible:-outline-offset-2";

const tabActive = "border-primary text-primary";

const tabIdle = "border-transparent text-secondary hover:text-ink";

export function tabClass(selected: boolean): string {
  return `${tabBase} ${selected ? tabActive : tabIdle}`;
}
