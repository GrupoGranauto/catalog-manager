// Estado de un boton de accion asincrona. Modulo puro (sin React) para probarlo con `npm test`.
//
// El estado `loading` lo decide quien usa el boton, a partir del proceso REAL (una solicitud en curso). Aqui no hay temporizadores.

export interface ButtonStateInput {
  loading?: boolean;
  disabled?: boolean;
}

export interface ButtonState {
  // Atributo `disabled` del boton: mientras carga siempre esta deshabilitado.
  disabled: boolean;
  // `aria-busy`: el proceso sigue en curso.
  busy: boolean;
}

export function buttonState({ loading = false, disabled = false }: ButtonStateInput): ButtonState {
  return { disabled: loading || disabled, busy: loading };
}

// Un clic solo llega al callback si el boton esta libre. Un `disabled` ya impide los clics del usuario; esto cubre tambien clics sinteticos y envios repetidos antes de que React pinte.
export function shouldRunClick(state: ButtonState): boolean {
  return !state.disabled;
}
