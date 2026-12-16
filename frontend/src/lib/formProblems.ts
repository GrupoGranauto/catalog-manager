// Errores de un formulario con controles nativos (organizaciones, catalogos, campos): un mensaje por campo en español, tambien para un texto obligatorio con solo espacios. Modulo puro.

export const MSG_FIELD_REQUIRED = "Este campo es obligatorio.";
export const MSG_FIELD_EMAIL = "Escribe un correo válido.";
export const MSG_FIELD_INVALID = "El valor no tiene un formato válido.";

export interface ControlLike {
  id: string;
  value: string;
  willValidate: boolean;
  required?: boolean;
  title?: string;
  validity: { valid: boolean; typeMismatch?: boolean; patternMismatch?: boolean };
}

export function controlProblem(control: ControlLike): string | null {
  if (!control.willValidate) {
    return null;
  }

  if (control.required && control.value.trim() === "") {
    return MSG_FIELD_REQUIRED;
  }

  if (control.validity.valid) {
    return null;
  }

  if (control.validity.typeMismatch) {
    return MSG_FIELD_EMAIL;
  }

  return control.validity.patternMismatch && control.title ? `${control.title}.` : MSG_FIELD_INVALID;
}

// En el orden del formulario: el primero recibe el foco.
export function controlProblems(controls: Iterable<ControlLike>): [string, string][] {
  return [...controls].flatMap((control): [string, string][] => {
    const problem = control.id ? controlProblem(control) : null;

    return problem ? [[control.id, problem]] : [];
  });
}
