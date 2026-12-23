"use client";

import { AlertCircle, Check } from "lucide-react";
import { useEffect, useState } from "react";

import AutoInsightsLoader from "@/components/ui/AutoInsightsLoader";
import Badge from "@/components/ui/Badge";
import { authFetch } from "@/lib/authFetch";

interface ImageStatusProps {
  catalogId: string;
  registroId: string;
  fieldName: string;
}

interface ImageStatusResponse {
  exists: boolean;
  status: "available" | "missing" | "not_registered";
  filename: string | null;
}

const API_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

export default function ImageStatus({
  catalogId,
  registroId,
  fieldName,
}: ImageStatusProps) {
  const [data, setData] =
    useState<ImageStatusResponse | null>(null);

  const [error, setError] =
    useState(false);

  useEffect(() => {
    async function checkImage() {
      try {
        const response = await authFetch(
          `${API_URL}/images/catalogs/${catalogId}/records/${registroId}/exists?field_name=${encodeURIComponent(fieldName)}`
        );

        if (!response.ok) {
          throw new Error();
        }

        const result =
          await response.json();

        setData(result);
      } catch {
        setError(true);
      }
    }

    checkImage();
  }, [
    catalogId,
    registroId,
    fieldName,
  ]);

  // «Si» y «No» no reciben foco: la columna y el texto visible ya dicen lo mismo y serian una parada de Tab por fila. Raton y toque conservan el tooltip; el lector de pantalla, el texto completo.
  if (error) {
    return (
      <span tabIndex={0} data-tooltip="No se pudo verificar la imagen" className="inline-flex rounded-full">
        <Badge tone="danger">
          <AlertCircle className="mr-1 h-3 w-3" aria-hidden="true" />
          Error
          <span className="sr-only">: No se pudo verificar la imagen</span>
        </Badge>
      </span>
    );
  }

  if (!data) {
    return (
      <span className="inline-flex items-center gap-1 text-xs text-muted">
        <AutoInsightsLoader size="sm" decorative />
        Validando...
      </span>
    );
  }

  if (data.status === "available") {
    return (
      <span data-tooltip="La imagen está disponible" className="inline-flex rounded-full">
        <Badge tone="success">
          <Check className="mr-1 h-3 w-3" aria-hidden="true" />
          Sí
          <span className="sr-only">: La imagen está disponible</span>
        </Badge>
      </span>
    );
  }

  if (data.status === "missing") {
    return (
      <span tabIndex={data.filename ? 0 : undefined} data-tooltip={data.filename || undefined} className="inline-flex rounded-full">
        <Badge tone="danger">
          No encontrada
          {data.filename && <span className="sr-only">: {data.filename}</span>}
        </Badge>
      </span>
    );
  }

  return (
    <span data-tooltip="Este registro no tiene imagen registrada" className="inline-flex rounded-full">
      <Badge tone="neutral">
        No
        <span className="sr-only">: Este registro no tiene imagen registrada</span>
      </Badge>
    </span>
  );
}