"use client";

import { AlertTriangle, HelpCircle } from "lucide-react";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

import LoadingButton from "@/components/ui/LoadingButton";
import { btnSecondary } from "@/components/ui/buttons";
import { isTopDialog, popDialog, pushDialog } from "@/lib/dialogStack";

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  // "danger": acción destructiva (botón rojo). "primary": confirmación normal.
  tone?: "danger" | "primary";
  confirmDisabled?: boolean;
  // Proceso en curso (una solicitud real): el boton de confirmar muestra el loader con `loadingLabel`, queda deshabilitado y el dialogo no se cierra ni con Escape, ni con el fondo, ni con
  // Cancelar hasta que termine.
  loading?: boolean;
  loadingLabel?: string;
  onConfirm: () => void;
  onCancel: () => void;
  // Contenido extra (p. ej. escribir el nombre para confirmar). Un campo con
  // data-autofocus recibe el foco al abrir.
  children?: ReactNode;
}

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

// Reemplazo visual de window.confirm / window.prompt: mismo flujo (aceptar o
// cancelar), con el estilo de la app, foco atrapado y cierre con Escape.
export default function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = "Aceptar",
  cancelLabel = "Cancelar",
  tone = "danger",
  confirmDisabled = false,
  loading = false,
  loadingLabel,
  onConfirm,
  onCancel,
  children,
}: ConfirmDialogProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const onCancelRef = useRef(onCancel);
  const loadingRef = useRef(loading);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    onCancelRef.current = onCancel;
    loadingRef.current = loading;
  }, [onCancel, loading]);

  useEffect(() => {
    if (!open) {
      return;
    }

    const previouslyFocused = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;

    const token = pushDialog();

    document.body.style.overflow = "hidden";

    const preferred =
      dialogRef.current?.querySelector<HTMLElement>("[data-autofocus]") ||
      cancelRef.current;

    preferred?.focus();

    function handleKey(event: KeyboardEvent) {
      // Con dialogos apilados solo reacciona el de arriba.
      if (!isTopDialog(token)) {
        return;
      }

      if (event.key === "Escape") {
        event.preventDefault();

        if (!loadingRef.current) {
          onCancelRef.current();
        }

        return;
      }

      if (event.key !== "Tab" || !dialogRef.current) {
        return;
      }

      const items = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE)
      );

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

  const Icon = tone === "danger" ? AlertTriangle : HelpCircle;

  return createPortal(
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
      <div
        className="absolute inset-0 bg-overlay"
        onClick={loading ? undefined : onCancel}
        aria-hidden="true"
      />

      <div
        ref={dialogRef}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        className="relative w-full max-w-100 rounded-ai-lg border border-line bg-surface p-6 shadow-ai-2"
      >
        <div className="flex items-start gap-4">
          <span
            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full ${
              tone === "danger"
                ? "bg-danger-soft text-danger"
                : "bg-primary-soft text-primary"
            }`}
          >
            <Icon className="h-5 w-5" aria-hidden="true" />
          </span>

          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="text-xl font-semibold text-ink">
              {title}
            </h2>

            {description && (
              <div
                id={descriptionId}
                className="mt-2 text-sm leading-relaxed text-secondary"
              >
                {description}
              </div>
            )}

            {children && <div className="mt-4">{children}</div>}
          </div>
        </div>

        <div className="mt-6 flex justify-end gap-3">
          <button
            ref={cancelRef}
            type="button"
            onClick={onCancel}
            disabled={loading}
            className={btnSecondary}
          >
            {cancelLabel}
          </button>

          <LoadingButton
            variant={tone === "danger" ? "dangerSolid" : "primary"}
            loading={loading}
            loadingLabel={loadingLabel}
            disabled={confirmDisabled}
            onClick={onConfirm}
          >
            {confirmLabel}
          </LoadingButton>
        </div>
      </div>
    </div>,
    document.body
  );
}
