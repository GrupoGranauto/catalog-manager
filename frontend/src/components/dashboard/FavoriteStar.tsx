"use client";

import { Star } from "lucide-react";
import { useState } from "react";

import { authFetch } from "@/lib/authFetch";
import { FAVORITE_FAILED, FAVORITE_LIMIT_REACHED, FAVORITE_UNAVAILABLE, favoriteLabel, favoriteMethod, favoritePath } from "@/lib/favorites";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function limitMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };

    return typeof body.detail === "string" && body.detail ? body.detail : FAVORITE_LIMIT_REACHED;
  } catch {
    return FAVORITE_LIMIT_REACHED;
  }
}

// Estrella de favorito (Auto Insights: icono de accion de fila). El cambio se muestra al instante y se revierte si el servidor no lo confirma; el aviso va en una region de estado.
export default function FavoriteStar({
  organizationId,
  catalogId,
  catalogName,
  initial,
  onChange,
}: {
  organizationId: string;
  catalogId: string;
  catalogName: string;
  initial: boolean;
  onChange?: (isFavorite: boolean) => void;
}) {
  const [favorite, setFavorite] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function toggle() {
    if (busy) {
      return;
    }

    const next = !favorite;

    setBusy(true);
    setMessage(null);
    setFavorite(next);

    try {
      const response = await authFetch(`${API_URL}${favoritePath(organizationId, catalogId)}`, { method: favoriteMethod(next) });

      if (!response.ok) {
        setFavorite(!next);
        setMessage(response.status === 503 ? FAVORITE_UNAVAILABLE : response.status === 409 ? await limitMessage(response) : FAVORITE_FAILED);

        return;
      }

      onChange?.(next);
    } catch {
      setFavorite(!next);
      setMessage(FAVORITE_FAILED);
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="inline-flex items-center">
      <button
        type="button"
        onClick={toggle}
        aria-pressed={favorite}
        aria-label={favoriteLabel(catalogName, favorite)}
        data-tooltip={favoriteLabel(catalogName, favorite)}
        aria-disabled={busy || undefined}
        className={`inline-flex h-8 w-8 items-center justify-center rounded-md text-muted transition-colors hover:bg-hover hover:text-ink ${busy ? "opacity-60" : ""}`}
      >
        <Star className={`h-4 w-4 ${favorite ? "fill-accent text-primary" : ""}`} strokeWidth={1.75} aria-hidden="true" />
      </button>

      <span role="status" aria-live="polite" className={message ? "ml-1 text-xs text-danger" : "sr-only"}>
        {message ?? ""}
      </span>
    </span>
  );
}
