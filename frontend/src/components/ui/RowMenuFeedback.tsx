"use client";

import { createPortal } from "react-dom";

import { useRowMenuHost } from "@/components/ui/RowActionsMenu";
import { useRowActionFeedback } from "@/lib/rowActionFeedback";

// Progreso y error de una acción de fila, dibujados FUERA del panel del menú (que se oculta al cerrarse): junto al disparador ⋮, en el contenedor que RowActionsMenu reserva para ello. Es
// retroalimentación en línea (no un Toast): `role="status"` mientras la operación sigue y `role="alert"` si la API la rechazó. El estado vive en `lib/rowActionFeedback` bajo la clave de la
// entidad, así que cerrar o reabrir el menú no lo borra y la tarjeta móvil y la tabla (ambas en el DOM; la oculta es `display:none` y no se anuncia) muestran el mismo mensaje.
export function RowMenuFeedbackMessages({ pending, error }: { pending: string | null; error: string | null }) {
  return (
    <>
      {pending && (
        <p role="status" aria-live="polite" className="mt-1 max-w-48 whitespace-normal text-right text-xs text-secondary">
          {pending}
        </p>
      )}

      {error && (
        <p role="alert" className="mt-1 max-w-48 whitespace-normal text-right text-xs text-danger">
          {error}
        </p>
      )}
    </>
  );
}

export default function RowMenuFeedback({ feedbackKey }: { feedbackKey: string }) {
  const host = useRowMenuHost();
  const { pending, error } = useRowActionFeedback(feedbackKey);

  if (!host || (!pending && !error)) {
    return null;
  }

  return createPortal(<RowMenuFeedbackMessages pending={pending} error={error} />, host);
}
