"use client";

import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";

import { useAuth } from "@/context/AuthContext";
import { sessionSignature } from "@/lib/navigation";
import { useThemeSync } from "@/lib/useTheme";

// Ultima identidad dibujada en esta pestaña (sobrevive a cerrar e iniciar sesion sin recargar).
let lastSignature: string | null = null;

// Mantiene la interfaz al dia con los permisos efectivos: vuelve a comprobarlos al navegar y al volver a la pestaña (con un minimo entre comprobaciones) y, si cambiaron la persona o
// sus roles, vuelve a pedir las paginas dibujadas por el servidor. No dibuja nada; la autorizacion sigue siendo del backend.
export default function SessionSync() {
  const pathname = usePathname();
  const router = useRouter();
  const { appUser, recheck } = useAuth();
  const signature = sessionSignature(appUser);

  // USR-08: preferencia de tema de la persona que entra.
  useThemeSync();

  useEffect(() => {
    recheck();
  }, [pathname, recheck]);

  // «Atrás»/«Adelante» recupera la pagina guardada en el navegador, que puede ser de antes de un cambio de permisos o de cuenta: se vuelve a pedir al servidor.
  // Se aplaza para que Next termine primero de restaurar la ruta.
  useEffect(() => {
    let pending: number | undefined;

    function handleRestore() {
      window.clearTimeout(pending);
      pending = window.setTimeout(() => router.refresh(), 0);
    }

    window.addEventListener("popstate", handleRestore);

    return () => {
      window.clearTimeout(pending);
      window.removeEventListener("popstate", handleRestore);
    };
  }, [router]);

  useEffect(() => {
    function handleVisible() {
      if (document.visibilityState === "visible") {
        recheck();
      }
    }

    document.addEventListener("visibilitychange", handleVisible);

    return () => document.removeEventListener("visibilitychange", handleVisible);
  }, [recheck]);

  useEffect(() => {
    if (!signature) {
      return;
    }

    if (lastSignature !== null && lastSignature !== signature) {
      router.refresh();
    }

    lastSignature = signature;
  }, [signature, router]);

  return null;
}
