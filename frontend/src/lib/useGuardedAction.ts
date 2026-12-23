"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState, useTransition } from "react";

import { createActionGuard, runGuarded, type GuardedOutcome } from "@/lib/asyncAction";
import { settledWithin } from "@/lib/visibleData";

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

// OPS-04: como `useRefreshPending`, pero devuelve una promesa que se cumple cuando llega la lectura nueva (o cuando el componente se desmonta porque su fila ya no existe). Quien tiene un
// turno de fila lo espera DENTRO del turno: la accion no vuelve a ofrecerse con datos viejos, ni en la tabla ni en la tarjeta. La espera es acotada: `false` = la lectura no llego a tiempo y las
// filas visibles siguen siendo las viejas; quien llama debe mantenerlas bloqueadas.
export function useRefreshAndWait() {
  const router = useRouter();
  const [refreshing, startTransition] = useTransition();
  const waiting = useRef<(() => void)[]>([]);
  const mounted = useRef(true);

  const settle = useCallback(() => {
    waiting.current.splice(0).forEach((resolve) => resolve());
  }, []);

  useEffect(() => {
    if (!refreshing) {
      settle();
    }
  }, [refreshing, settle]);

  useEffect(() => {
    mounted.current = true;

    return () => {
      mounted.current = false;
      settle();
    };
  }, [settle]);

  return useCallback(
    (): Promise<boolean> => {
      // Si la fila ya se desmonto mientras la API respondia (paginar, buscar, navegar), nadie cumpliria la promesa y el turno quedaria tomado.
      if (!mounted.current) {
        router.refresh();

        return Promise.resolve(true);
      }

      return settledWithin(
        new Promise<void>((resolve) => {
          waiting.current.push(resolve);
          startTransition(() => router.refresh());
        })
      );
    },
    [router]
  );
}
