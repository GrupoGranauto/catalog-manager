"use client";

import type { ButtonHTMLAttributes, MouseEvent, ReactNode } from "react";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import { btnDanger, btnDangerSolid, btnPrimary, btnSecondary } from "@/components/ui/buttons";
import { buttonState, shouldRunClick } from "@/lib/loadingButton";

export type LoadingButtonVariant = "primary" | "secondary" | "danger" | "dangerSolid";

// Mismas clases del sistema (buttons.ts): este componente no define un boton visualmente nuevo.
const VARIANT_CLASS: Record<LoadingButtonVariant, string> = {
  primary: btnPrimary,
  secondary: btnSecondary,
  danger: btnDanger,
  dangerSolid: btnDangerSolid,
};

interface LoadingButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children"> {
  // Proceso en curso, segun el estado REAL de quien lo usa (una solicitud pendiente). Sin temporizadores.
  loading?: boolean;
  // Texto mientras carga ("Guardando..."). Sin el, se conserva el texto normal junto al indicador.
  loadingLabel?: string;
  // Nombre accesible completo mientras carga, cuando `loadingLabel` es su versión corta: se anuncia este y se ve el corto.
  loadingName?: string;
  variant?: LoadingButtonVariant;
  // Icono Lucide que acompaña a la etiqueta; mientras carga lo sustituye el loader, sin cambiar el ancho.
  icon?: ReactNode;
  children: ReactNode;
}

// Boton de accion asincrona. Mientras `loading` es true: queda deshabilitado, expone aria-busy, muestra el loader pequeno con el texto del proceso y no ejecuta onClick. El ancho no
// cambia al pasar a cargando: ambos contenidos ocupan el mismo espacio y solo uno es visible. `type` es "button" por omision; para enviar un formulario se pasa type="submit".
export default function LoadingButton({
  loading = false,
  loadingLabel,
  loadingName,
  variant = "primary",
  icon,
  disabled,
  type = "button",
  onClick,
  className = "",
  children,
  ...rest
}: LoadingButtonProps) {
  const state = buttonState({ loading, disabled });

  function handleClick(event: MouseEvent<HTMLButtonElement>) {
    if (!shouldRunClick(state)) {
      event.preventDefault();
      return;
    }

    onClick?.(event);
  }

  return (
    <button {...rest} type={type} disabled={state.disabled} aria-busy={state.busy || undefined} onClick={handleClick} className={`${VARIANT_CLASS[variant]} ${className}`.trim()}>
      <span className="inline-grid">
        <span className={`col-start-1 row-start-1 inline-flex items-center justify-center gap-2 ${loading ? "invisible" : ""}`}>
          {icon}
          {children}
        </span>

        <span className={`col-start-1 row-start-1 inline-flex items-center justify-center gap-2 ${loading ? "" : "invisible"}`} aria-hidden={!loading}>
          <AutoInsightsLoader size="sm" decorative />
          {loading && loadingName && loadingName !== loadingLabel ? (
            <>
              <span aria-hidden="true">{loadingLabel}</span>
              <span className="sr-only">{loadingName}</span>
            </>
          ) : (
            (loadingLabel ?? children)
          )}
        </span>
      </span>
    </button>
  );
}
