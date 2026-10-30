import Badge from "@/components/ui/Badge";

// Indicador de campo calculado. Es SEPARADO del badge del tipo (INT64, STRING...): el tipo no se reemplaza. No depende solo del color: lleva el simbolo «fx» y la palabra
// «Calculado» (la variante compacta, para encabezados estrechos, conserva el texto para lectores de pantalla y como tooltip).
export default function CalculatedBadge({
  compact = false,
  className = "",
}: {
  compact?: boolean;
  className?: string;
}) {
  if (compact) {
    return (
      <span
        title="Campo calculado"
        className={`ml-1.5 inline-flex items-center rounded border border-info-border bg-info-soft px-1 text-[11px] font-semibold italic leading-5 text-info ${className}`}
      >
        <span aria-hidden="true">fx</span>
        <span className="sr-only">Campo calculado</span>
      </span>
    );
  }

  return (
    <Badge tone="info" className={className}>
      <span aria-hidden="true" className="font-semibold italic">
        fx
      </span>
      Calculado
    </Badge>
  );
}
