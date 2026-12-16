"use client";

import { useEffect, useState } from "react";

import Alert from "@/components/ui/Alert";
import { SAVED_EVENT, takeSaved } from "@/lib/savedNotice";

const VISIBLE_MS = 6000;

// «Registro guardado» / «Cambios guardados» sobre la lista del catalogo, tras cerrar la captura o volver de la edicion.
export default function SavedNotice({ catalogId }: { catalogId: string }) {
  const [text, setText] = useState<string | null>(null);

  useEffect(() => {
    let timer: number | undefined;
    const show = () => {
      const next = takeSaved(catalogId);

      if (next) {
        setText(next);
        window.clearTimeout(timer);
        timer = window.setTimeout(() => setText(null), VISIBLE_MS);
      }
    };
    const first = window.setTimeout(show, 0);

    window.addEventListener(SAVED_EVENT, show);

    return () => {
      window.clearTimeout(first);
      window.clearTimeout(timer);
      window.removeEventListener(SAVED_EVENT, show);
    };
  }, [catalogId]);

  return text ? (
    <Alert tone="success" data-record-saved className="mb-4">
      {text}
    </Alert>
  ) : null;
}
