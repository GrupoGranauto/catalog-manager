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

  if (error) {
    return (
      <span title="No se pudo verificar la imagen">
        <Badge tone="danger">
          <AlertCircle className="mr-1 h-3 w-3" aria-hidden="true" />
          Error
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
      <span title="La imagen está disponible">
        <Badge tone="success">
          <Check className="mr-1 h-3 w-3" aria-hidden="true" />
          Sí
        </Badge>
      </span>
    );
  }

  if (data.status === "missing") {
    return (
      <span title={data.filename || ""}>
        <Badge tone="danger">No encontrada</Badge>
      </span>
    );
  }

  return (
    <span title="Este registro no tiene imagen registrada">
      <Badge tone="neutral">No</Badge>
    </span>
  );
}