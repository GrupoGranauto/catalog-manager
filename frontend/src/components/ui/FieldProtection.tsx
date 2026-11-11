import { Lock } from "lucide-react";

import { fieldTypeLabel } from "@/lib/fieldTypes";
import type { FieldProtection } from "@/lib/imageProtection";

// Senal visual de un campo PROTEGIDO (no se puede eliminar). Solo representa la proteccion que el backend ya aplica (imageProtection.ts); no define reglas. Pensado para crecer: un campo
// protegido por un requisito del catalogo (p. ej. un catalogo de objetivos) usa el mismo componente con su mensaje y, si aplica, el tipo requerido.

// Etiqueta corta para listas y tablas: candado + «Protegido»; el motivo completo va en el `title`.
export function FieldProtectionBadge({ protection }: { protection: FieldProtection }) {
  return (
    <span title={protection.message} className="inline-flex items-center gap-1 rounded-full border border-warning-border bg-warning-soft px-2 py-0.5 text-xs font-medium text-warning">
      <Lock className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
      Protegido
      <span className="sr-only">: {protection.message}</span>
    </span>
  );
}

// Aviso con el motivo completo (pantalla de edicion).
export function FieldProtectionNotice({ protection }: { protection: FieldProtection }) {
  return (
    <div role="note" className="flex items-start gap-2 rounded-lg border border-warning-border bg-warning-soft p-3 text-sm text-warning">
      <Lock className="mt-0.5 h-4 w-4 shrink-0" strokeWidth={1.75} aria-hidden="true" />

      <div className="space-y-1">
        <p className="font-medium">Campo protegido: no se puede eliminar.</p>
        <p>{protection.message}</p>
        {protection.requiredType && <p>Tipo requerido: {fieldTypeLabel(protection.requiredType)}.</p>}
        {protection.reason === "objective_required_field" && <p>Tampoco se puede cambiar a un tipo que deje sin cumplir ese requisito.</p>}
      </div>
    </div>
  );
}
