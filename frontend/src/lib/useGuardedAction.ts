"use client";

import { useRouter } from "next/navigation";
import { useCallback, useRef, useState, useTransition } from "react";

import { createActionGuard, runGuarded, type GuardedOutcome } from "@/lib/asyncAction";

// Una accion con espera: `busy` refleja la solicitud REAL en curso (sin temporizadores) y un segundo envio mientras dura se ignora (el turno lo lleva un guard fuera del render, asi dos
// clics seguidos no arrancan dos solicitudes aunque React aun no haya pintado `busy`). Las excepciones no se propagan: salen como `failed` y el turno queda libre.
export function useGuardedAction() {
  const guard = useRef(createActionGuard());
  const [busy, setBusy] = useState(false);

  const run = useCallback(async function run<T>(action: () => Promise<T>): Promise<GuardedOutcome<T>> {
    if (guard.current.busy) {
      return { status: "ignored" };
    }

    setBusy(true);

    try {
      return await runGuarded(guard.current, action);
    } finally {
      setBusy(false);
    }
  }, []);

  return { run, busy };
}

// Guarda SINCRONA de un envio (formularios y botones que ya llevan su propio estado `saving`): el `disabled` de React se aplica despues del siguiente render y dos envios en el mismo instante
// podian arrancar dos solicitudes (en DEV se crearon dos catalogos iguales con dos envios del formulario en la misma pasada). El turno vive fuera del render: `tryStart()` es false si ya hay
// una solicitud activa y `finish()` se llama SIEMPRE en el `finally` (con exito o error).
export function useSubmitGuard() {
  const [guard] = useState(createActionGuard);

  return guard;
}

// `router.refresh()` dentro de una transicion: `refreshing` sigue en true hasta que el servidor devuelve los datos nuevos. Asi el indicador de carga no se apaga entre la respuesta de la
// API y la lista ya actualizada.
export function useRefreshPending() {
  const router = useRouter();
  const [refreshing, startTransition] = useTransition();

  const refresh = useCallback(() => {
    startTransition(() => router.refresh());
  }, [router]);

  return { refresh, refreshing };
}
