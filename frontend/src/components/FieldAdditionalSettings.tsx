import type { ReactNode } from "react";

import { FieldProtectionNotice } from "@/components/ui/FieldProtection";
import Switch from "@/components/ui/Switch";
import { MSG_CALCULATED_NOT_CAPTURED } from "@/lib/calculatedFields";
import type { FieldProtection } from "@/lib/imageProtection";

export const MSG_REQUIRED_HELP = "Los registros deberán capturar un valor en este campo.";
// D8: mismo texto que el rechazo del servidor.
export const MSG_IMAGE_NOT_REQUIRED = "Por ahora un campo de imagen no puede ser obligatorio.";

// Configuracion avanzada: secundaria (cerrada, con «Próximamente») pero con un contenedor listo para crecer. Hoy no tiene opciones; cuando existan (identificador estable, campo que dispara
// una nueva vigencia, configuracion historica) entran como `children` sin tocar el resto de la pantalla.
export function AdvancedFieldSettings({ children }: { children?: ReactNode }) {
  return (
    <details className="group border-t border-line pt-4">
      <summary className="cursor-pointer text-sm font-medium text-secondary">
        Configuración avanzada <span className="ml-1 text-xs font-normal text-muted">(próximamente)</span>
      </summary>

      <div data-slot="advanced-settings" className="mt-3 space-y-4">
        {children ?? <p className="text-sm text-muted">Todavía no hay nada que configurar.</p>}
      </div>
    </details>
  );
}

interface FieldAdditionalSettingsProps {
  // Id del interruptor de Obligatorio.
  requiredId: string;
  calculated: boolean;
  obligatorio: boolean;
  onObligatorioChange: (value: boolean) => void;
  disabled?: boolean;
  // Campo de imagen en el que todavia no se puede activar «Obligatorio».
  imageBlocked?: boolean;
  // Si el campo esta protegido (no se puede eliminar) se senala aqui; solo representa la proteccion existente.
  protection?: FieldProtection | null;
  // Otras opciones de configuracion (p. ej. el orden en la edicion): van entre Obligatorio y la configuracion avanzada.
  children?: ReactNode;
}

// Contenido de «Configuración adicional» compartido por crear y editar: Obligatorio (interruptor), otras opciones, aviso de proteccion y configuracion avanzada. NO contiene lo esencial del
// campo (nombre, etiqueta, tipo, modalidad): eso va en «Información del campo». Un campo calculado no se captura: Obligatorio queda apagado y bloqueado.
export default function FieldAdditionalSettings({ requiredId, calculated, obligatorio, onObligatorioChange, disabled = false, imageBlocked = false, protection = null, children }: FieldAdditionalSettingsProps) {
  return (
    <div className="space-y-5">
      <Switch
        id={requiredId}
        checked={calculated || imageBlocked ? false : obligatorio}
        onChange={onObligatorioChange}
        disabled={disabled || calculated || imageBlocked}
        label="Obligatorio"
        description={calculated ? `${MSG_CALCULATED_NOT_CAPTURED} No es obligatorio.` : imageBlocked ? MSG_IMAGE_NOT_REQUIRED : MSG_REQUIRED_HELP}
      />

      {children}

      {protection && <FieldProtectionNotice protection={protection} />}

      <AdvancedFieldSettings />
    </div>
  );
}
