import type { ReactNode } from "react";

import ButtonGroup from "@/components/ui/ButtonGroup";

// Acciones al final de un formulario: la secundaria (Cancelar) y después la primaria (Guardar/Crear), alineadas a la derecha y separadas del contenido por un filete. Comparten ancho y alto
// (ButtonGroup); en móvil se apilan a todo el ancho en el mismo orden (la primaria al final, como en el recorrido por teclado). Una acción destructiva NO va aquí: se separa en su propia sección.
// `sticky`: queda siempre a la vista al pie de la pantalla (formularios largos); con `card` queda fijo por omisión.
// `modalFooterClass`: el mismo pie en una ventana (Modal, relleno de 24 px), alrededor de su ButtonGroup. `dock="panel"`: al pie de Configuración, también cuando el contenido es corto.
// `card`: el formulario va dentro de un recuadro blanco; el pie queda integrado en su base (fondo suave, filete superior y esquinas inferiores redondeadas).
export const modalFooterClass = "sticky -bottom-6 z-10 -mx-6 -mb-6 border-t border-line bg-surface px-6 py-4";
const panelFooterClass = "sticky bottom-0 z-10 mt-auto border-t border-line bg-surface py-3";

export default function FormActions({ children, card = false, sticky = card, dock }: { children: ReactNode; sticky?: boolean; card?: boolean; dock?: "panel" }) {
  if (dock) {
    return (
      <div className={panelFooterClass}>
        <ButtonGroup>{children}</ButtonGroup>
      </div>
    );
  }

  return (
    <div data-sticky-actions={sticky ? "" : undefined} className={card ? `${sticky ? "sticky bottom-0 z-10 " : ""}rounded-b-lg border-t border-line bg-surface-alt px-5 py-3 sm:px-6` : sticky ? "sticky bottom-0 z-10 -mx-4 border-t border-line bg-surface/95 px-4 py-3 backdrop-blur sm:-mx-6 sm:px-6" : "border-t border-line pt-5"}>
      <ButtonGroup>{children}</ButtonGroup>
    </div>
  );
}
