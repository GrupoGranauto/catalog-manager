// Decisión de ButtonGroup: fila de columnas iguales o pila. Funciones puras para poder probarlas sin navegador.

// Ancho de una fila en la que todas las columnas miden lo que el botón más ancho.
export function equalRowWidth(widths: number[], gap: number): number {
  return widths.length === 0 ? 0 : Math.max(...widths) * widths.length + gap * (widths.length - 1);
}

// Se apila solo si esa fila no cabe. Recibe anchos NATURALES (los del contenido), así que la decisión no depende de cómo esté dibujado ahora y no puede alternar sin fin.
export function mustStack(naturalWidths: number[], gap: number, availableWidth: number): boolean {
  return equalRowWidth(naturalWidths, gap) > availableWidth + 1;
}
