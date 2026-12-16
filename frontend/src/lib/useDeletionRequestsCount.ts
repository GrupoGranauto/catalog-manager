"use client";

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { authFetch } from "@/lib/authFetch";
import { DELETION_REQUESTS_CHANGED_EVENT, pendingCountFrom, shouldRefetch } from "@/lib/deletionRequestsBadge";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

const DELETION_REQUESTS_PATH = "/deletion-requests";

// Conteo de solicitudes de borrado pendientes para el menu lateral. Solo lee cuando `enabled` (SUPER_ADMIN: el mismo criterio que el enlace del menu); para cualquier otra persona no hay
// llamada ni dato. Una sola lectura del endpoint existente al entrar, al volver de /deletion-requests, tras una mutacion (evento) y al volver a la pestaña (con un minimo de 30 s entre
// lecturas): no hay sondeo periodico. Un fallo no rompe el menu: conserva el ultimo numero conocido o no muestra nada.
export function useDeletionRequestsCount(enabled: boolean): number | null {
  const pathname = usePathname();
  const [count, setCount] = useState<number | null>(null);
  const lastFetchedAt = useRef<number | null>(null);
  const latestRequest = useRef(0);
  const previousPath = useRef<string | null>(null);

  const load = useCallback(
    async (force: boolean) => {
      if (!enabled || !shouldRefetch({ lastFetchedAt: lastFetchedAt.current, now: Date.now(), force })) {
        return;
      }

      const request = ++latestRequest.current;

      try {
        // Catalogos y usuarios pendientes de aprobacion; si la segunda lectura falla se muestra solo la primera.
        const [response, users] = await Promise.all([
          authFetch(`${API_URL}/admin/deletion-requests`),
          authFetch(`${API_URL}/admin/user-deletion-requests`).catch(() => null),
        ]);

        if (!response.ok) {
          return;
        }

        const catalogs = pendingCountFrom(await response.json());
        const pendingUsers = users?.ok ? pendingCountFrom(await users.json()) : null;
        const next = catalogs === null ? null : catalogs + (pendingUsers ?? 0);

        // Una respuesta vieja nunca pisa a una mas reciente.
        if (request === latestRequest.current && next !== null) {
          lastFetchedAt.current = Date.now();
          setCount(next);
        }
      } catch {
        // Sin conexion o error del servidor: el menu sigue como estaba.
      }
    },
    [enabled]
  );

  // Al entrar a la app y en cada cambio de ruta. Entrar o salir de /deletion-requests fuerza la lectura (el estado pudo cambiar ahi); las demas navegaciones respetan el minimo entre lecturas.
  useEffect(() => {
    const touchesRequestsPage = pathname === DELETION_REQUESTS_PATH || previousPath.current === DELETION_REQUESTS_PATH;

    previousPath.current = pathname;
    void load(touchesRequestsPage);
  }, [pathname, load]);

  useEffect(() => {
    if (!enabled) {
      return;
    }

    const onChanged = () => void load(true);
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        void load(false);
      }
    };

    window.addEventListener(DELETION_REQUESTS_CHANGED_EVENT, onChanged);
    document.addEventListener("visibilitychange", onVisible);

    return () => {
      window.removeEventListener(DELETION_REQUESTS_CHANGED_EVENT, onChanged);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled, load]);

  return enabled ? count : null;
}
