import { CircleAlert } from "lucide-react";
import type { ReactNode } from "react";

import InfoHint from "@/components/ui/InfoHint";

// Clases compartidas para inputs/selects con el nuevo diseño.
export const inputClass =
  "min-h-10 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-muted outline-none transition-colors duration-100 hover:border-muted focus:border-primary focus:ring-1 focus:ring-primary aria-invalid:border-danger aria-invalid:focus:border-danger aria-invalid:focus:ring-danger disabled:cursor-not-allowed disabled:bg-hover disabled:text-muted";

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

      {children}

      {hint && !error && <p className="mt-2 text-xs text-muted">{hint}</p>}
      {error && (
        <p className="mt-2 flex items-start gap-1.5 text-xs text-danger">
          <CircleAlert className="mt-px h-3.5 w-3.5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
          {error}
        </p>
      )}
    </div>
  );
}
