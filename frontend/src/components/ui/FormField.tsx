import { CircleAlert } from "lucide-react";
import { cloneElement, isValidElement, type ReactElement, type ReactNode } from "react";

import InfoHint from "@/components/ui/InfoHint";

// Clases compartidas para inputs/selects con el nuevo diseño.
export const inputClass =
  "min-h-10 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-muted outline-none transition-colors duration-100 hover:border-muted focus:border-primary focus:ring-1 focus:ring-primary aria-invalid:border-danger aria-invalid:focus:border-danger aria-invalid:focus:ring-danger disabled:cursor-not-allowed disabled:bg-hover disabled:text-muted";

const NATIVE_CONTROLS = ["input", "select", "textarea"];

// Id del texto de ayuda o de error de un campo. Un control que no es nativo (selector de referencia, zona de carga) lo recibe como `describedBy`.
export const messageId = (htmlFor: string): string => `${htmlFor}-mensaje`;

// Enlaza el control nativo con su ayuda o su error (lo lee el lector de pantalla) y lo marca como no valido. Lo que el control ya declare se respeta.
function describe(children: ReactNode, id: string | undefined, error: boolean): ReactNode {
  if (!id || !isValidElement(children) || typeof children.type !== "string" || !NATIVE_CONTROLS.includes(children.type)) {
    return children;
  }

  const control = children as ReactElement<{ "aria-describedby"?: string; "aria-invalid"?: unknown }>;
  const own = control.props["aria-describedby"];

  return cloneElement(control, {
    "aria-describedby": own ? `${own} ${id}` : id,
    ...(error ? { "aria-invalid": true } : {}),
  });
}

interface FormFieldProps {
  label: string;
  htmlFor?: string;
  required?: boolean;
  hint?: string;
  // Descripcion funcional del campo: se muestra con un icono de informacion junto a la etiqueta.
  info?: string | null;
  error?: string | null;
  children: ReactNode;
  className?: string;
}

export default function FormField({
  label,
  htmlFor,
  required,
  hint,
  info,
  error,
  children,
  className = "",
}: FormFieldProps) {
  const describedBy = htmlFor && (hint || error) ? messageId(htmlFor) : undefined;

  return (
    <div className={className}>
      <div className="mb-2 flex items-center">
        <label
          htmlFor={htmlFor}
          className="block text-[13px] font-medium text-secondary"
        >
          {label}
          {required && <span className="ml-0.5 text-danger">*</span>}
        </label>

        {info && <InfoHint text={info} />}
      </div>

      {describe(children, describedBy, Boolean(error))}

      {hint && !error && <p id={describedBy} className="mt-2 text-xs text-muted">{hint}</p>}
      {error && (
        <p id={describedBy} className="mt-2 flex items-start gap-1.5 text-xs text-danger">
          <CircleAlert className="mt-px h-3.5 w-3.5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
          {error}
        </p>
      )}
    </div>
  );
}
