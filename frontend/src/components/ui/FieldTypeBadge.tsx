import Badge, { type BadgeTone } from "@/components/ui/Badge";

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

export default function FieldTypeBadge({ tipo }: { tipo: string }) {
  return <Badge tone={TYPE_TONES[tipo.toUpperCase()] || "neutral"}>{tipo}</Badge>;
}
