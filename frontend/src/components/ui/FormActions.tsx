import type { ReactNode } from "react";

import ButtonGroup from "@/components/ui/ButtonGroup";

// Acciones al final de un formulario: la secundaria (Cancelar) y después la primaria (Guardar/Crear), alineadas a la derecha y separadas del contenido por un filete. Comparten ancho y alto
// (ButtonGroup); en móvil se apilan a todo el ancho en el mismo orden (la primaria al final, como en el recorrido por teclado). Una acción destructiva NO va aquí: se separa en su propia sección.
export default function FormActions({ children }: { children: ReactNode }) {
  return (
    <div className="border-t border-line pt-5">
      <ButtonGroup>{children}</ButtonGroup>
    </div>
  );
}
