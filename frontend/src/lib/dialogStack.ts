// Pila de dialogos abiertos (Modal y ConfirmDialog). Modulo puro (sin React) para probarlo con `npm test`.
//
// Cada dialogo escucha el teclado en `document`; con dialogos apilados (p. ej. «Configurar usuario» y encima «Conceder acceso») solo el de ARRIBA debe reaccionar a Escape y Tab,
// o un Escape cerraria todos a la vez.

const stack: symbol[] = [];

export function pushDialog(): symbol {
  const token = Symbol("dialog");

  stack.push(token);

  return token;
}

export function popDialog(token: symbol): void {
  const index = stack.indexOf(token);

  if (index >= 0) {
    stack.splice(index, 1);
  }
}

export function isTopDialog(token: symbol): boolean {
  return stack[stack.length - 1] === token;
}
