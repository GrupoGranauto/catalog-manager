"use client";

import { useEffect, useState } from "react";

import { authFetch } from "@/lib/authFetch";
import { accessUserPhotoUrl } from "@/services/access";

// Fotografia privada de OTRA persona (solo administradores autorizados; `enabled` false = el backend informo que los perfiles no estan disponibles, no se pide nada): se pide con el token y se dibuja desde un `blob:` local que se libera al salir. Sin foto o sin permiso: null.
export function useUserPhoto(userId: string, version = 0, enabled = true): string | null {
  const [photo, setPhoto] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    const controller = new AbortController();
    let url: string | null = null;

    authFetch(accessUserPhotoUrl(userId), { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok || controller.signal.aborted) return;

        url = URL.createObjectURL(await response.blob());
        setPhoto(url);
      })
      .catch(() => undefined);

    return () => {
      controller.abort();
      setPhoto(null);

      if (url) URL.revokeObjectURL(url);
    };
  }, [userId, version, enabled]);

  return photo;
}
