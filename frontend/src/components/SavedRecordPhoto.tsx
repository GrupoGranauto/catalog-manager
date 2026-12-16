"use client";

import { useEffect, useState } from "react";

import { authFetch } from "@/lib/authFetch";

interface SavedRecordPhotoProps {
  catalogId: string;
  registroId: string;
  fieldName: string;
  label: string;
}

type PhotoState = { kind: "loading" } | { kind: "ready"; url: string } | { kind: "missing" } | { kind: "error" };

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export const PHOTO_MESSAGES = {
  loading: "Cargando la foto guardada…",
  missing: "La foto guardada no se encontró en el almacenamiento.",
  error: "No pudimos mostrar la foto guardada.",
};

// Foto guardada de un registro. Se pide con la sesion y se dibuja desde un `blob:` local que se libera al salir: la respuesta no trae direccion ni ruta del servidor.
export default function SavedRecordPhoto({ catalogId, registroId, fieldName, label }: SavedRecordPhotoProps) {
  const [photo, setPhoto] = useState<PhotoState>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    let url: string | null = null;

    authFetch(`${API_URL}/images/catalogs/${catalogId}/records/${registroId}?field_name=${encodeURIComponent(fieldName)}`, { signal: controller.signal })
      .then(async (response) => {
        const blob = response.ok ? await response.blob() : null;

        if (controller.signal.aborted) return;

        if (!blob) {
          setPhoto({ kind: response.status === 404 ? "missing" : "error" });
          return;
        }

        url = URL.createObjectURL(blob);
        setPhoto({ kind: "ready", url });
      })
      .catch(() => {
        if (!controller.signal.aborted) setPhoto({ kind: "error" });
      });

    return () => {
      controller.abort();
      setPhoto({ kind: "loading" });

      if (url) URL.revokeObjectURL(url);
    };
  }, [catalogId, registroId, fieldName]);

  if (photo.kind === "ready") {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img src={photo.url} alt={`Foto guardada: ${label}`} onError={() => setPhoto({ kind: "error" })} className="mb-2 max-h-40 max-w-full rounded-lg border border-line object-contain" />
    );
  }

  return (
    <p role="status" className="mb-2 text-sm text-muted">
      {PHOTO_MESSAGES[photo.kind]}
    </p>
  );
}
