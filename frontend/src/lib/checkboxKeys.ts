// Teclas de un checkbox dentro de un formulario. Modulo puro (sin React) para probarlo con `npm test`.
//
// En el navegador, Enter sobre un <input type="checkbox"> dentro de un formulario valido lo envia (envio implicito) sin alternar la casilla. El teclado accesible del checkbox es Espacio.

export interface KeyEventLike {
  key: string;
  preventDefault: () => void;
}

// Enter NO envia el formulario por accidente (ni alterna nada). Espacio, Tab, Escape y el resto siguen su comportamiento nativo.
export function handleCheckboxKeyDown(event: KeyEventLike): void {
  if (event.key === "Enter") {
    event.preventDefault();
  }
}
