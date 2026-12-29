"use client";

import Badge from "@/components/ui/Badge";
import { deletionKey, type DeletionKind } from "@/lib/deletionQueue";
import { useRowActionFeedback } from "@/lib/rowActionFeedback";

// Estado de una solicitud de borrado: «Pendiente», o «Eliminando…» mientras se procesa su aprobacion. Las solicitudes de usuarios no muestran nada mientras estan pendientes.
export default function DeletionStatusBadge({ kind, id, idle }: { kind: DeletionKind; id: string; idle?: string }) {
  const { pending } = useRowActionFeedback(deletionKey(kind, id));
  const label = pending ?? idle;

  return label ? <Badge tone="warning">{label}</Badge> : null;
}
