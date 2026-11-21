import { CircleAlert, CircleCheck, Info, TriangleAlert, type LucideIcon } from "lucide-react";
import type { HTMLAttributes, ReactNode } from "react";

// AI DS: Alert. Aviso en linea (no es un dialogo ni un toast): borde de 1 px y fondo suave del tono, icono Lucide de 16 px y texto de 14 px. UNICO patron para errores, advertencias,
// confirmaciones e informacion dentro de formularios, dialogos y paginas; sustituye a las cajas hechas a mano (borde con opacidad, fondo suave y padding distintos en cada pantalla).
// Solo usa tokens de la paleta (con modo oscuro) y ningun estilo en linea. El estado lo comunica el texto y el rol; el color y el icono lo refuerzan.
export type AlertTone = "info" | "success" | "warning" | "danger";

const TONES: Record<AlertTone, { box: string; icon: LucideIcon; role: "alert" | "status" }> = {
  info: { box: "border-info-border bg-info-soft text-info", icon: Info, role: "status" },
  success: { box: "border-success-border bg-success-soft text-success", icon: CircleCheck, role: "status" },
  warning: { box: "border-warning-border bg-warning-soft text-warning", icon: TriangleAlert, role: "status" },
  danger: { box: "border-danger-border bg-danger-soft text-danger", icon: CircleAlert, role: "alert" },
};

interface AlertProps extends Omit<HTMLAttributes<HTMLDivElement>, "title"> {
  tone?: AlertTone;
  // Titulo corto en negrita encima del texto (opcional).
  title?: ReactNode;
  // Acciones junto al aviso (botones o enlaces); en pantallas angostas pasan debajo del texto.
  actions?: ReactNode;
  // Icono propio del concepto (p. ej. un candado para «protegido») EN LUGAR del icono del tono; nunca se suma a el: un aviso muestra siempre un solo icono.
  icon?: LucideIcon;
  children?: ReactNode;
}

// `role` por omision: `alert` para el error (se anuncia de inmediato) y `status` para el resto. Se puede cambiar (p. ej. `note` para una nota fija que no cambia).
export default function Alert({ tone = "info", title, actions, icon, role, className = "", children, ...rest }: AlertProps) {
  const style = TONES[tone];
  const Icon = icon ?? style.icon;

  return (
    <div role={role ?? style.role} className={`flex flex-wrap items-start gap-x-2 gap-y-3 rounded-lg border p-3 text-sm ${style.box} ${className}`.trim()} {...rest}>
      <Icon className="mt-0.5 h-4 w-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />

      <div className="min-w-0 flex-1 basis-56 space-y-1">
        {title && <p className="font-medium">{title}</p>}

        {children}
      </div>

      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}
