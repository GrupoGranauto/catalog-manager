"use client";

import { RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import LoadingButton from "@/components/ui/LoadingButton";
import { authFetch } from "@/lib/authFetch";
import { REFRESH_INTERVAL_MS, lastUpdateLabel } from "@/lib/dashboard";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

// Última actualización de los indicadores, actualización manual y actualización automática cada hora.
// `path` es el endpoint del resumen (el mismo que dibuja la página): con `?refresh=true` el backend recalcula en lugar de reutilizar su caché y la página vuelve a pedirlo.
// Solo se actualiza mientras la pestaña está visible; si estuvo oculta más de una hora, se actualiza al volver.
export default function RefreshControl({ path, updatedAt }: { path: string; updatedAt: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const lastRun = useRef(0);
  const running = useRef(false);

  const refresh = useCallback(async () => {
    if (running.current) {
      return;
    }

    running.current = true;
    setBusy(true);
    setFailed(false);

    try {
      const response = await authFetch(`${API_URL}${path}${path.includes("?") ? "&" : "?"}refresh=true`);

      if (!response.ok) {
        throw new Error("sin actualizar");
      }

      lastRun.current = Date.now();
      router.refresh();
    } catch {
      setFailed(true);
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, [path, router]);

  useEffect(() => {
    lastRun.current = Date.now();                      // la página se acaba de dibujar con datos recientes

    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible" && Date.now() - lastRun.current >= REFRESH_INTERVAL_MS) {
        void refresh();
      }
    }, 60_000);

    function onVisible() {
      if (document.visibilityState === "visible" && Date.now() - lastRun.current >= REFRESH_INTERVAL_MS) {
        void refresh();
      }
    }

    document.addEventListener("visibilitychange", onVisible);

    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refresh]);

  return (
    <div className="flex flex-col items-end gap-1">
      <LoadingButton variant="secondary" loading={busy} loadingLabel="Actualizando..." onClick={() => void refresh()}>
        <RefreshCw className="h-4 w-4" aria-hidden="true" />
        Actualizar
      </LoadingButton>

      <p className="max-w-xs text-right text-xs text-muted" aria-live="polite">
        {failed ? "No se pudo actualizar. Se muestran los últimos datos disponibles." : lastUpdateLabel(updatedAt)}
      </p>
    </div>
  );
}
