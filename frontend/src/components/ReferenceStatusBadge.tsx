import Badge from "@/components/ui/Badge";
import { stateLabel, stateTone } from "@/lib/referenceFields";

// Estado de una referencia con texto (no solo color): Válida, Vacía, No encontrada, Llave repetida en origen o Inactiva.
export default function ReferenceStatusBadge({ state }: { state: string | null | undefined }) {
  return <Badge tone={stateTone(state)}>{stateLabel(state)}</Badge>;
}
