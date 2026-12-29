"use client";

import { createPortal } from "react-dom";

import { useRowMenuHost } from "@/components/ui/RowActionsMenu";
import { useRowActionFeedback } from "@/lib/rowActionFeedback";
import { useRowLockProgress } from "@/lib/rowActionLock";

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

// `lock` (acciones sin diálogo): si el turno de la entidad sigue tomado por ESA operación, se muestra su progreso aunque la instancia que la inició ya no esté montada (el aviso publicado se
// limpia al desmontar, el turno no). Solo cuando el texto coincide: otra operación sobre la misma entidad no se anuncia aquí.
// `errorsOnly`: la fila ya muestra el progreso en otro sitio (su etiqueta de estado).
export default function RowMenuFeedback({ feedbackKey, lock, errorsOnly = false }: { feedbackKey: string; lock?: { key: string; progress: string }; errorsOnly?: boolean }) {
  const host = useRowMenuHost();
  const { pending: published, error } = useRowActionFeedback(feedbackKey);
  const held = useRowLockProgress(lock?.key);
  const pending = errorsOnly ? null : (published ?? (lock && held === lock.progress ? lock.progress : null));

  if (!host || (!pending && !error)) {
    return null;
  }

  return createPortal(<RowMenuFeedbackMessages pending={pending} error={error} />, host);
}
