import type { ReactNode } from "react";

interface SwitchProps {
  // Id del control (el boton con role="switch"); la etiqueta y el texto de ayuda se enlazan con el.
  id: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: ReactNode;
  // Texto de ayuda bajo la etiqueta (lo lee el lector de pantalla como descripcion).
  description?: ReactNode;
  disabled?: boolean;
  className?: string;
}

const TRACK =
  "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors duration-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:cursor-not-allowed disabled:opacity-50";

// Interruptor del sistema de diseno para valores si/no (Obligatorio, activo...). Accesible: boton con role="switch" y aria-checked, etiqueta clicable, texto de ayuda como descripcion y
// foco visible. No es un formulario nativo: quien lo usa guarda el valor en su estado. Con `disabled` no cambia y se ve atenuado.
export default function Switch({ id, checked, onChange, label, description, disabled = false, className = "" }: SwitchProps) {
  const descriptionId = `${id}-description`;

  return (
    <div className={`flex items-start gap-3 ${className}`.trim()}>
      <button
        id={id}
        type="button"
        role="switch"
        aria-checked={checked}
        aria-describedby={description ? descriptionId : undefined}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        data-state={checked ? "on" : "off"}
        className={`${TRACK} ${checked ? "bg-primary" : "bg-line-strong"}`}
      >
        <span aria-hidden="true" className={`inline-block h-4 w-4 rounded-full bg-on-primary shadow-sm transition-transform duration-100 ${checked ? "translate-x-6" : "translate-x-1"}`} />
      </button>

      <div className="min-w-0">
        <label htmlFor={id} className={`block text-sm font-medium ${disabled ? "text-muted" : "cursor-pointer text-ink"}`}>
          {label}
        </label>

        {description && (
          <p id={descriptionId} className="mt-0.5 text-xs text-muted">
            {description}
          </p>
        )}
      </div>
    </div>
  );
}
