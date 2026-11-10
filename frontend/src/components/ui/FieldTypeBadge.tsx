import Badge, { type BadgeTone } from "@/components/ui/Badge";
import { fieldTypeLabel } from "@/lib/fieldTypes";

const TYPE_TONES: Record<string, BadgeTone> = {
  STRING: "neutral",
  INT64: "primary",
  NUMERIC: "primary",
  BOOL: "warning",
  DATE: "accent",
  DATETIME: "accent",
  TIMESTAMP: "accent",
  IMAGEN: "success",
};

// Nombre amigable con el tipo real entre parentesis ("Texto (STRING)"); un tipo desconocido se muestra tal cual.
export default function FieldTypeBadge({ tipo }: { tipo: string }) {
  return <Badge tone={TYPE_TONES[tipo.toUpperCase()] || "neutral"}>{fieldTypeLabel(tipo)}</Badge>;
}
