"use client";

import { useEffect, useState } from "react";

import Alert from "@/components/ui/Alert";
import { authFetch } from "@/lib/authFetch";
import { consumersNote, incomingSummary, type IncomingReference, type ReferenceConsumer } from "@/lib/referenceFields";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Aviso compacto de quien usa la llave de ESTE catalogo (otros catalogos y datos publicados de objetivos). Solo informa: el bloqueo lo decide el servidor.
export default function ReferenceDependencies({ catalogId }: { catalogId: string }) {
  const [incoming, setIncoming] = useState<IncomingReference[]>([]);
  const [consumers, setConsumers] = useState<ReferenceConsumer[] | null>(null);

  useEffect(() => {
    let cancelled = false;

    authFetch(`${API_URL}/catalogs/${encodeURIComponent(catalogId)}/references`)
      .then(async (response) => (response.ok ? ((await response.json()) as { data: IncomingReference[]; consumidores?: ReferenceConsumer[] }) : null))
      .then((body) => {
        if (!cancelled && body) {
          setIncoming(body.data);
          setConsumers(body.consumidores ?? null);
        }
      })
      .catch(() => {});

    return () => {
      cancelled = true;
    };
  }, [catalogId]);

  const published = consumersNote(consumers);

  if (incoming.length === 0 && published === null) {
    return null;
  }

  const named = incomingSummary(incoming, () => false).named;

  return (
    <Alert tone="info" title="Catálogos que referencian a este">
      {incoming.length > 0 && (
        <p>
          {incoming.length === 1 ? "1 campo de otro catálogo apunta" : `${incoming.length} campos de otros catálogos apuntan`} a este catálogo
          {named.length > 0 ? `: ${named.join(", ")}` : ""}. Mientras existan, no se pueden borrar ni cerrar los registros referenciados ni eliminar el catálogo.
        </p>
      )}
      {published && <p>{published}</p>}
    </Alert>
  );
}
