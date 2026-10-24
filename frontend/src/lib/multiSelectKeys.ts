// Teclas del selector multiple (MultiSelect). Modulo puro (sin React) para probarlo con `npm test`.
//
// El buscador de la lista es un <input type="text"> DENTRO del formulario: por defecto, Enter ahi dispara el envio implicito del formulario (si ya es valido). Se impide en el origen.

export interface KeyEventLike {
  key: string;
  preventDefault: () => void;
}

// Enter en el buscador NO envia el formulario (no hay una opcion «activa» en el buscador: filtrar es todo lo que hace). Otras teclas siguen su curso normal.
export function handleSearchKeyDown(event: KeyEventLike): void {
  if (event.key === "Enter") {
    event.preventDefault();
  }
}

// Enter o Espacio sobre una opcion enfocada la alterna; el li no es un control de formulario, pero se cancela igualmente el comportamiento por defecto.
export function handleOptionKeyDown(event: KeyEventLike, toggle: () => void): void {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    toggle();
  }
}
