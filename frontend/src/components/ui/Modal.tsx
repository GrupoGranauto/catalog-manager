"use client";

import { X } from "lucide-react";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { isTopDialog, popDialog, pushDialog } from "@/lib/dialogStack";

interface ModalProps {
  open: boolean;
  title: string;
  description?: ReactNode;
  onClose: () => void;
  children: ReactNode;
  // "lg": para formularios con varias secciones (p. ej. conceder acceso a varias organizaciones). "full": casi toda la ventana (captura ampliada). "panel": ventana con navegación propia (Configuración): alto fijo y el scroll lo pone el contenido. En móvil ocupa casi todo el ancho siempre.
  size?: "md" | "lg" | "full" | "panel";
  // Acción propia de la cabecera, junto a «Cerrar» (p. ej. ampliar).
  headerAction?: ReactNode;
  // Con datos capturados un clic fuera o un Escape accidental no deben cerrar. «Cerrar» y las acciones del contenido siguen igual.
  closeOnOverlay?: boolean;
  closeOnEscape?: boolean;
  // Operacion en curso: no se cierra por ninguna via hasta conocer su resultado.
  busy?: boolean;
}

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

// Dialogo de formulario (a diferencia de ConfirmDialog, que solo confirma): foco atrapado, Escape y clic fuera cierran.
export default function Modal({ open, title, description, onClose, children, size = "md", headerAction, closeOnOverlay = true, closeOnEscape = true, busy = false }: ModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  const closeOnEscapeRef = useRef(closeOnEscape && !busy);
  const titleId = useId();

  useEffect(() => {
    onCloseRef.current = onClose;
    closeOnEscapeRef.current = closeOnEscape && !busy;
  }, [onClose, closeOnEscape, busy]);

  useEffect(() => {
    if (!open) {
      return;
    }

    const previouslyFocused = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;

    const token = pushDialog();

    document.body.style.overflow = "hidden";
    // El elemento marcado manda; sin marca, el primer control.
    (dialogRef.current?.querySelector<HTMLElement>("[data-autofocus]") ?? dialogRef.current?.querySelector<HTMLElement>("input, select, button"))?.focus();

    function handleKey(event: KeyboardEvent) {
      // Con dialogos apilados solo reacciona el de arriba.
      if (!isTopDialog(token)) {
        return;
      }

      if (event.key === "Escape") {
        event.preventDefault();

        if (closeOnEscapeRef.current) {
          onCloseRef.current();
        }

        return;
      }

      if (event.key !== "Tab" || !dialogRef.current) {
        return;
      }

      const items = Array.from(dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));

      if (items.length === 0) {
        return;
      }

      const first = items[0];
      const last = items[items.length - 1];

      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    document.addEventListener("keydown", handleKey);

    return () => {
      document.removeEventListener("keydown", handleKey);
      popDialog(token);
      document.body.style.overflow = previousOverflow;
      previouslyFocused?.focus?.();
    };
  }, [open]);

  if (!open) {
    return null;
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-overlay" onClick={closeOnOverlay && !busy ? onClose : undefined} aria-hidden="true" />

      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className={`relative ${
          size === "panel"
            ? "flex h-[calc(100dvh-2rem)] w-full max-w-280 flex-col overflow-hidden sm:h-[min(48rem,calc(100dvh-4rem))]"
            : `w-full overflow-y-auto ${size === "full" ? "h-[calc(100vh-2rem)] max-w-full" : `max-h-[calc(100vh-4rem)] ${size === "lg" ? "max-w-200" : "max-w-140"}`}`
        } rounded-ai-lg border border-line bg-surface p-6 shadow-ai-2`}
      >
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <h2 id={titleId} className="text-xl font-semibold text-ink">
              {title}
            </h2>

            {description && <div className="mt-1 text-sm text-secondary">{description}</div>}
          </div>

          <div className="flex items-center gap-1">
            {headerAction}

            <button
              type="button"
              onClick={onClose}
              disabled={busy}
              aria-label="Cerrar"
              className="rounded-md p-1.5 text-muted transition-colors duration-100 hover:bg-hover hover:text-ink disabled:cursor-not-allowed disabled:opacity-50"
            >
              <X className="h-5 w-5" aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className={size === "panel" ? "mt-4 min-h-0 flex-1" : "mt-4"}>{children}</div>
      </div>
    </div>,
    document.body
  );
}
