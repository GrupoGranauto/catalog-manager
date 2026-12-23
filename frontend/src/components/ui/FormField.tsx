import { CircleAlert } from "lucide-react";
import { Children, cloneElement, isValidElement, useId, type ReactElement, type ReactNode } from "react";

import InfoHint from "@/components/ui/InfoHint";

// Clases compartidas para inputs/selects con el nuevo diseño.
export const inputClass =
  "min-h-10 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-muted outline-none transition-colors duration-100 hover:border-muted focus:border-primary focus:ring-1 focus:ring-primary aria-invalid:border-danger aria-invalid:focus:border-danger aria-invalid:focus:ring-danger disabled:cursor-not-allowed disabled:bg-hover disabled:text-muted";

const NATIVE_CONTROLS = ["input", "select", "textarea"];

// Id del texto de ayuda o de error de un campo. Un control que no es nativo (selector de referencia, zona de carga) lo recibe como `describedBy`.
export const messageId = (htmlFor: string): string => `${htmlFor}-mensaje`;

// Controles nativos que reciben el enlace: el hijo directo, o el que este dentro de contenedores DOM (A-05). Un componente propio no se puede recorrer: recibe `describedBy` de quien lo usa.
function isNativeControl(node: ReactNode): boolean {
  return isValidElement(node) && typeof node.type === "string" && NATIVE_CONTROLS.includes(node.type);
}

function hasNativeControl(node: ReactNode): boolean {
  if (isNativeControl(node)) {
    return true;
  }

  if (!isValidElement(node) || typeof node.type !== "string") {
    return false;
  }

  return Children.toArray((node as ReactElement<{ children?: ReactNode }>).props.children).some(hasNativeControl);
}

// Enlaza el control nativo con su ayuda o su error (lo lee el lector de pantalla), lo marca como no valido y, si el campo es obligatorio, lo declara. Lo que el control ya declare se respeta.
// Solo se toca el primer control encontrado.
function describe(children: ReactNode, id: string | undefined, error: boolean, required: boolean): ReactNode {
  if ((!id && !required) || !hasNativeControl(children)) {
    return children;
  }

  if (isNativeControl(children)) {
    const control = children as ReactElement<{ "aria-describedby"?: string; "aria-invalid"?: unknown; "aria-required"?: unknown; required?: boolean }>;
    const own = control.props["aria-describedby"];

    return cloneElement(control, {
      ...(id ? { "aria-describedby": own ? `${own} ${id}` : id } : {}),
      ...(error ? { "aria-invalid": true } : {}),
      ...(required && !control.props.required ? { "aria-required": true } : {}),
    });
  }

  const wrapper = children as ReactElement<{ children?: ReactNode }>;
  let done = false;
  // Sin `Children.toArray`: reasigna las claves y React volveria a montar los controles (se pierde el foco a media escritura).
  const list = Array.isArray(wrapper.props.children) ? wrapper.props.children : [wrapper.props.children];

  return cloneElement(
    wrapper,
    undefined,
    ...list.map((child) => {
      if (done || !hasNativeControl(child)) {
        return child;
      }

      done = true;

      return describe(child, id, error, required);
    })
  );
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
  // A-03: sin `htmlFor` la etiqueta nombra a un grupo de controles (p. ej. casillas), no a uno solo.
  const groupId = useId();
  const groupLabel = htmlFor ? undefined : `${groupId}-etiqueta`;
  const groupMessage = !htmlFor && (hint || error) ? `${groupId}-mensaje` : undefined;
  const messageTarget = describedBy ?? groupMessage;
  // A-04: el asterisco se oculta solo cuando el control ya declara que es obligatorio.
  const starIsRedundant = Boolean(required) && hasNativeControl(children);

  return (
    <div className={className} role={groupLabel ? "group" : undefined} aria-labelledby={groupLabel} aria-describedby={groupMessage}>
      <div className="mb-2 flex items-center">
        <label
          id={groupLabel}
          htmlFor={htmlFor}
          className="block text-[13px] font-medium text-secondary"
        >
          {label}
          {required && <span aria-hidden={starIsRedundant || undefined} className="ml-0.5 text-danger">*</span>}
        </label>

        {info && <InfoHint text={info} />}
      </div>

      {describe(children, describedBy, Boolean(error), Boolean(required))}

      {hint && !error && <p id={messageTarget} className="mt-2 text-xs text-muted">{hint}</p>}
      {error && (
        <p id={messageTarget} className="mt-2 flex items-start gap-1.5 text-xs text-danger">
          <CircleAlert className="mt-px h-3.5 w-3.5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
          {error}
        </p>
      )}
    </div>
  );
}
