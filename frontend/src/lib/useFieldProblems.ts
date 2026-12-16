import { useState, type FormEvent, type RefObject } from "react";

import { controlProblems, type ControlLike } from "@/lib/formProblems";

// Validacion de un formulario `noValidate`: todos los errores a la vez, junto a su campo, y el foco en el primero.
export function useFieldProblems(form: RefObject<HTMLFormElement | null>) {
  const [problems, setProblems] = useState<Record<string, string>>({});

  function validate(): boolean {
    const controls = [...(form.current?.elements ?? [])].filter((item) => "willValidate" in item && "value" in item) as unknown as ControlLike[];
    const found = controlProblems(controls);

    setProblems(Object.fromEntries(found));

    if (found.length > 0) {
      document.getElementById(found[0][0])?.focus();
    }

    return found.length === 0;
  }

  // Al corregir un campo desaparece su error.
  function clear(event: FormEvent<HTMLFormElement>) {
    const id = (event.target as HTMLElement).id;

    setProblems((current) => (id in current ? Object.fromEntries(Object.entries(current).filter(([key]) => key !== id)) : current));
  }

  return { problems, validate, clear };
}
