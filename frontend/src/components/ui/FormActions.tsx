import type { ReactNode } from "react";

// Acciones al final de un formulario: la secundaria (Cancelar) y después la primaria (Guardar/Crear), alineadas a la derecha y separadas del contenido por un filete. En móvil se apilan a
// todo el ancho con la primaria arriba. Una acción destructiva NO va aquí: se separa en su propia sección.
export default function FormActions({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-col-reverse gap-3 border-t border-line pt-5 sm:flex-row sm:items-center sm:justify-end [&>*]:w-full sm:[&>*]:w-auto">
      {children}
    </div>
  );
}
